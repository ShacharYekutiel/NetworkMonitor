// [1.10] The AWS cloud map page (`/cloud`, feature `cloud_inventory`). While OFF: no menu entry,
// /cloud is exactly the unknown-path page and nothing under /api/cloud is requested. While ON:
// the menu entry, the map (ECharts replaced by a fake that records the series and the click
// handler), resources, changes and the resource panel.
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../i18n';
import { ToastProvider } from '../components/toast';
import { AuthProvider } from '../hooks/auth';
import { ThemeProvider } from '../hooks/theme';
import { AppRoutes } from '../router';
import { adminUser, mockFetch, type Call, type Route } from '../test/v13';
import { expectEveryFieldHasHelp } from '../test/help';
import type {
  AwsResource,
  AwsResourceDetail,
  CloudChange,
  CloudGraph,
} from '../api/typesAwsInventory';

type Handler = (p: unknown) => void;
type SeriesDatum = { id: string; x: number; y: number };
const fake: { handlers: Record<string, Handler[]>; data: SeriesDatum[] } = {
  handlers: {},
  data: [],
};

vi.mock('../lib/echarts', async (orig) => {
  const real = await orig<typeof import('../lib/echarts')>();
  return {
    ...real,
    initChart: () => ({
      on: (ev: string, fn: Handler) => (fake.handlers[ev] ??= []).push(fn),
      setOption: (o: { series?: { data?: SeriesDatum[] }[] }) => {
        if (o.series) fake.data = o.series[0].data ?? [];
      },
      resize: () => undefined,
      dispose: () => undefined,
    }),
  };
});

beforeAll(async () => {
  await i18n.changeLanguage('en');
  Element.prototype.scrollIntoView ??= () => {};
});
beforeEach(() => {
  fake.handlers = {};
  fake.data = [];
});
function stubResizeObserver() {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
    },
  );
}
afterEach(() => vi.unstubAllGlobals());

function clickNode(id: string) {
  act(() => {
    for (const h of fake.handlers.click ?? []) h({ dataType: 'node', data: { id } });
  });
}

const res = (id: number, type: string, resource_id: string, extra: Partial<AwsResource> = {}) =>
  ({
    id,
    account_id: '111111111111',
    region: 'eu-west-1',
    type,
    resource_id,
    parent_id: null,
    vpc_id: null,
    name: null,
    cidrs: [],
    state: 'available',
    data: {},
    first_seen: '2026-12-01T10:00:00Z',
    last_seen: '2026-12-09T10:00:00Z',
    deleted_at: null,
    ...extra,
  }) as AwsResource;

const vpc = res(10, 'vpc', 'vpc-0aa', { name: 'prod', cidrs: ['10.0.0.0/16'] });
const subnet = res(11, 'subnet', 'subnet-01', {
  vpc_id: 'vpc-0aa',
  parent_id: 'vpc-0aa',
  name: 'app-a',
  cidrs: ['10.0.1.0/24'],
  data: { az: 'eu-west-1a', tags: { team: 'net' } },
});

const n = (id: string, type: string, label: string, extra: object = {}) => ({
  id,
  type,
  label,
  state: null,
  resource_id: null,
  device_ids: [],
  group: null,
  ...extra,
});

function mkGraph(expand: string[], extra: Partial<CloudGraph> = {}): CloudGraph {
  const open = expand.includes('vpc-0aa');
  return {
    level: 'structure',
    nodes: [
      n('acct:111111111111', 'account', 'prod-acct (111111111111)'),
      n('vpc:vpc-0aa', 'vpc', 'prod (vpc-0aa)', { state: 'available', resource_id: 10 }),
      n('subnet:subnet-01', 'subnet', 'app-a (subnet-01)', {
        state: 'available',
        resource_id: 11,
        count: open ? null : 2,
      }),
      n('igw:igw-1', 'igw', 'igw-1', { state: 'attached', resource_id: 12 }),
      n('internet', 'internet', 'Internet'),
      ...(open ? [n('eni:eni-1', 'eni', 'eni-1', { state: 'in-use', resource_id: 13 })] : []),
    ],
    edges: [
      {
        id: 'a|v',
        source: 'acct:111111111111',
        target: 'vpc:vpc-0aa',
        kind: 'structure',
        state: null,
      },
      {
        id: 'v|s',
        source: 'vpc:vpc-0aa',
        target: 'subnet:subnet-01',
        kind: 'structure',
        state: null,
      },
      { id: 'v|i', source: 'vpc:vpc-0aa', target: 'igw:igw-1', kind: 'structure', state: 'down' },
      { id: 'i|n', source: 'igw:igw-1', target: 'internet', kind: 'structure', state: null },
    ],
    notes: [],
    stale_regions: [],
    ...extra,
  };
}

const detail: AwsResourceDetail = {
  ...vpc,
  data: { dhcp_options_id: 'dopt-1', tags: { Name: 'prod' } },
  children: [subnet],
  changes: [{ time: '2026-12-08T10:00:00Z', kind: 'updated', change: { state: ['a', 'b'] } }],
  flows: null,
};

const change = (id: number, kind: CloudChange['kind'] = 'created'): CloudChange => ({
  id,
  time: '2026-12-08T10:00:00Z',
  account_id: '111111111111',
  region: 'eu-west-1',
  type: 'subnet',
  resource_id: `subnet-${id}`,
  vpc_id: 'vpc-0aa',
  name: `net-${id}`,
  kind,
  change: { cidrs: ['10.0.0.0/24'], state: 'available' },
});

type Opts = { on: boolean; graph?: (q: URLSearchParams) => CloudGraph; extra?: Route };

function routes({ on, graph, extra }: Opts): Route {
  return (m, url, body) => {
    const x = extra?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, preferences: {} } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: 'en', features: { cloud_inventory: on } },
      };
    if (!on && url.startsWith('/api/cloud'))
      return {
        status: 409,
        body: { error: { code: 'feature_disabled', message: 'off', details: null } },
      };
    const u = new URL(url, 'http://x');
    if (u.pathname === '/api/cloud/accounts')
      return {
        status: 200,
        body: [
          {
            id: 1,
            account_id: '111111111111',
            name: 'prod-acct',
            regions: ['eu-west-1'],
            all_regions: false,
            status: {},
          },
        ],
      };
    if (u.pathname === '/api/cloud/graph')
      return {
        status: 200,
        body: (graph ?? ((q) => mkGraph(q.getAll('expand'))))(u.searchParams),
      };
    if (u.pathname === '/api/cloud/resources')
      return { status: 200, body: { items: [vpc], total: 1, page: 1, page_size: 1000 } };
    if (u.pathname === '/api/cloud/resources/10') return { status: 200, body: detail };
    if (u.pathname === '/api/cloud/changes')
      return { status: 200, body: { items: [], next_cursor: null } };
    return undefined;
  };
}

function mount(path: string, opts: Opts): Call[] {
  const calls = mockFetch(routes(opts));
  stubResizeObserver();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <MemoryRouter initialEntries={[path]}>
            <AuthProvider>
              <AppRoutes />
            </AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>
    </ThemeProvider>,
  );
  return calls;
}

const cloudCalls = (calls: Call[]) => calls.filter((c) => c.url.startsWith('/api/cloud'));
const menuLink = () => document.querySelector('#nm-menu a[href="/cloud"]');

async function settled(calls: Call[]) {
  await waitFor(() =>
    expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
  );
  // the menu's entries are known (the sheet is closed: out of the accessibility tree)
  await waitFor(() => expect(document.querySelector('#nm-menu a[href="/events"]')).toBeTruthy());
}

describe('[1.10] /cloud while cloud_inventory is OFF', () => {
  it('has no menu entry, renders the unknown-path page and requests nothing under /api/cloud', async () => {
    const calls = mount('/cloud', { on: false });
    await settled(calls);
    const box = await screen.findByText(i18n.t('errors.not_found'));
    const cloudHtml = box.closest('[role="alert"]')?.outerHTML ?? box.outerHTML;
    expect(screen.queryByTestId('cloud-page')).toBeNull();
    expect(menuLink()).toBeNull();
    await new Promise((r) => setTimeout(r, 50));
    expect(cloudCalls(calls)).toEqual([]);

    // the same as any unknown path
    cleanup();
    const other = mount('/no-such-page', { on: false });
    await settled(other);
    const box2 = await screen.findByText(i18n.t('errors.not_found'));
    expect(box2.closest('[role="alert"]')?.outerHTML ?? box2.outerHTML).toBe(cloudHtml);
  });

  it('a failing /api/settings/public ends in the unknown-path page, never an endless spinner', async () => {
    const calls = mount('/cloud', {
      on: true,
      extra: (_m, url) =>
        url.startsWith('/api/settings/public')
          ? { status: 500, body: { error: { code: 'internal', message: 'x', details: null } } }
          : undefined,
    });
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    expect(await screen.findByText(i18n.t('errors.not_found'))).toBeTruthy();
    expect(screen.queryByTestId('cloud-page')).toBeNull();
    expect(cloudCalls(calls)).toEqual([]);
  });

  it('other pages make no /api/cloud request and show no entry either', async () => {
    const calls = mount('/events', { on: false });
    await settled(calls);
    await new Promise((r) => setTimeout(r, 50));
    expect(menuLink()).toBeNull();
    expect(cloudCalls(calls)).toEqual([]);
  });
});

describe('[1.10] /cloud while cloud_inventory is ON', () => {
  it('shows the menu entry (en and he) and the map with the graph nodes', async () => {
    const calls = mount('/cloud', { on: true });
    await screen.findByTestId('cloud-page');
    await waitFor(() => expect(menuLink()).toBeTruthy());
    expect(menuLink()).toHaveAttribute('aria-label', 'Cloud');
    await screen.findByTestId('cloud-graph');
    await waitFor(() =>
      expect(fake.data.map((d) => d.id)).toEqual([
        'acct:111111111111',
        'vpc:vpc-0aa',
        'subnet:subnet-01',
        'igw:igw-1',
        'internet',
      ]),
    );
    const g = cloudCalls(calls).find((c) => c.url.startsWith('/api/cloud/graph'))!;
    expect(g.url).toContain('level=structure');
    expect(g.url).not.toContain('expand=');
    // the list view carries the same nodes, with the folded ENI count
    const list = screen.getByTestId('map-node-list');
    expect(within(list).getByText('app-a (subnet-01)')).toBeInTheDocument();
    expect(within(list).getByText('2 ENIs')).toBeInTheDocument();

    await act(() => i18n.changeLanguage('he'));
    await waitFor(() => expect(menuLink()).toHaveAttribute('aria-label', 'ענן'));
    await act(() => i18n.changeLanguage('en'));
  });

  it('clicking a VPC adds expand= (and again removes it); another node opens the panel', async () => {
    const calls = mount('/cloud', { on: true });
    await screen.findByTestId('cloud-graph');
    await waitFor(() => expect(fake.data.length).toBe(5));
    clickNode('vpc:vpc-0aa');
    await waitFor(() =>
      expect(
        cloudCalls(calls).some(
          (c) => c.url.startsWith('/api/cloud/graph') && c.url.includes('expand=vpc-0aa'),
        ),
      ).toBe(true),
    );
    await waitFor(() => expect(fake.data.map((d) => d.id)).toContain('eni:eni-1'));
    expect(screen.queryByTestId('cloud-resource-panel')).toBeNull();

    // collapse again (list button): back to the request without expand
    const before = cloudCalls(calls).length;
    fireEvent.click(document.querySelector('[data-node="vpc:vpc-0aa"]')!);
    await waitFor(() => expect(fake.data.map((d) => d.id)).not.toContain('eni:eni-1'));
    expect(
      cloudCalls(calls)
        .slice(before)
        .every((c) => !c.url.includes('expand=')),
    ).toBe(true);

    // the VPC's details from the picked strip
    fireEvent.click(
      within(screen.getByTestId('map-picked')).getByRole('button', { name: 'Details' }),
    );
    const panel = await screen.findByTestId('cloud-resource-panel');
    await within(panel).findByText('Contains');
    expect(calls.some((c) => c.url === '/api/cloud/resources/10')).toBe(true);
  });

  it('lists the stale regions in a banner', async () => {
    mount('/cloud', {
      on: true,
      graph: (q) => mkGraph(q.getAll('expand'), { stale_regions: ['111111111111:eu-west-1'] }),
    });
    const b = await screen.findByTestId('cloud-stale');
    expect(b).toHaveTextContent(
      'The last refresh of 111111111111:eu-west-1 could not read everything; this part may be out of date.',
    );
  });

  it('shows the empty state with a link to Settings → Cloud before any inventory', async () => {
    mount('/cloud', {
      on: true,
      graph: () => ({ ...mkGraph([]), nodes: [], edges: [], notes: ['no_inventory'] }),
    });
    const empty = await screen.findByTestId('cloud-empty');
    expect(empty).toHaveTextContent('No inventory yet — add an account in Settings → Cloud');
    expect(within(empty).getByRole('link')).toHaveAttribute('href', '/settings?tab=cloud');
    expect(screen.queryByTestId('cloud-graph')).toBeNull();
  });

  it('the account filter reaches the graph request', async () => {
    const calls = mount('/cloud', { on: true });
    await screen.findByTestId('cloud-graph');
    const sel = screen.getByTestId('map-account');
    await waitFor(() => expect(within(sel).getAllByRole('option').length).toBe(2));
    fireEvent.change(sel, { target: { value: '111111111111' } });
    await waitFor(() =>
      expect(
        cloudCalls(calls).some(
          (c) => c.url.startsWith('/api/cloud/graph') && c.url.includes('account_id=111111111111'),
        ),
      ).toBe(true),
    );
  });
});

describe('[1.10] /cloud Resources', () => {
  it('filters reach the query string, paging moves on, a row opens children and changes', async () => {
    const page = (p: number) => ({
      items: p === 1 ? [vpc] : [subnet],
      total: 120,
      page: p,
      page_size: 50,
    });
    const calls = mount('/cloud?tab=resources', {
      on: true,
      extra: (_m, url) => {
        const u = new URL(url, 'http://x');
        if (u.pathname === '/api/cloud/resources')
          return { status: 200, body: page(Number(u.searchParams.get('page') ?? 1)) };
        return undefined;
      },
    });
    const table = await screen.findByTestId('cloud-resources');
    await within(table).findByText('vpc-0aa');
    const resCalls = () =>
      cloudCalls(calls)
        .filter((c) => c.url.startsWith('/api/cloud/resources?'))
        .map((c) => new URL(c.url, 'http://x').searchParams);
    expect(resCalls()[0].get('page_size')).toBe('50');
    expect(resCalls()[0].has('include_deleted')).toBe(false);

    fireEvent.change(screen.getByTestId('res-type'), { target: { value: 'subnet' } });
    fireEvent.change(screen.getByTestId('res-q'), { target: { value: '10.0.1' } });
    fireEvent.click(screen.getByLabelText('Include deleted'));
    await waitFor(() => {
      const last = resCalls().at(-1)!;
      expect(last.get('type')).toBe('subnet');
      expect(last.get('q')).toBe('10.0.1');
      expect(last.get('include_deleted')).toBe('true');
      expect(last.get('page')).toBe('1');
    });

    fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
    await within(table).findByText('subnet-01');
    expect(resCalls().at(-1)!.get('page')).toBe('2');

    fireEvent.click(screen.getByRole('button', { name: 'Previous page' }));
    const row = await waitFor(() => {
      const r = document.querySelector('tr[data-resource="10"]');
      expect(r).toBeTruthy();
      return r as HTMLElement;
    });
    fireEvent.click(row);
    const panel = await screen.findByTestId('cloud-resource-panel');
    const children = await within(panel).findByTestId('panel-children');
    expect(within(children).getByText('app-a (subnet-01)')).toBeInTheDocument();
    const changes = within(panel).getByTestId('panel-changes');
    expect(within(changes).getByText('Updated')).toBeInTheDocument();
    expect(within(changes).getByText('state')).toBeInTheDocument();
    expect(within(panel).getByTestId('panel-data')).toHaveTextContent('dhcp_options_id');
    expect(within(panel).getByTestId('panel-data')).toHaveTextContent('{"Name":"prod"}');
    expect(within(panel).getByTestId('panel-cidrs')).toHaveTextContent('10.0.0.0/16');
  });
});

describe('[1.10] /cloud Changes', () => {
  it('loads more with next_cursor and filters by kind', async () => {
    const calls = mount('/cloud?tab=changes', {
      on: true,
      extra: (_m, url) => {
        const u = new URL(url, 'http://x');
        if (u.pathname !== '/api/cloud/changes') return undefined;
        const kind = u.searchParams.get('kind');
        if (kind)
          return { status: 200, body: { items: [change(7, 'deleted')], next_cursor: null } };
        if (u.searchParams.get('cursor') === '9')
          return { status: 200, body: { items: [change(8, 'updated')], next_cursor: null } };
        return { status: 200, body: { items: [change(10), change(9)], next_cursor: '9' } };
      },
    });
    const view = await screen.findByTestId('cloud-changes');
    await within(view).findByText('net-10');
    expect(within(view).getAllByText('cidrs, state').length).toBe(2);
    fireEvent.click(screen.getByTestId('chg-more'));
    await within(view).findByText('net-8');
    expect(
      [...view.querySelectorAll('[data-change]')].map((e) => e.getAttribute('data-change')),
    ).toEqual(['10', '9', '8']);
    expect(cloudCalls(calls).some((c) => c.url.includes('cursor=9'))).toBe(true);
    expect(screen.queryByTestId('chg-more')).toBeNull();

    fireEvent.change(screen.getByTestId('chg-kind'), { target: { value: 'deleted' } });
    await within(view).findByText('net-7');
    expect(within(view).queryByText('net-10')).toBeNull();
    expect(cloudCalls(calls).some((c) => c.url.includes('kind=deleted'))).toBe(true);
  });
});

describe('[help] /cloud: every filter has its (i) help', () => {
  it('Map (account, region, VPC), Resources (type, search, include deleted), Changes (kind)', async () => {
    mount('/cloud', { on: true });
    const map = await screen.findByTestId('cloud-map');
    expect(expectEveryFieldHasHelp(map)).toEqual({ fields: 3, covered: 3 });
    cleanup();
    mount('/cloud?tab=resources', { on: true });
    const resources = await screen.findByTestId('cloud-resources');
    expect(expectEveryFieldHasHelp(resources)).toEqual({ fields: 3, covered: 3 });
    cleanup();
    mount('/cloud?tab=changes', { on: true });
    const changes = await screen.findByTestId('cloud-changes');
    expect(expectEveryFieldHasHelp(changes)).toEqual({ fields: 1, covered: 1 });
  });
});
