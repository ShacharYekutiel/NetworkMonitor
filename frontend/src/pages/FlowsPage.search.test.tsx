// [1.10.0 search] B: the ONE search bar of the Flows page, AWS scope (architecture § 15.2.29), the
// records table, saved filters, the URL, CSV export and the limits panel — against the frozen
// api.md "[1.10.0 search]" shapes with a mocked fetch.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useEffect } from 'react';
import { useLocation } from 'react-router';
import i18n from '../i18n';
import { adminUser, Wrap } from '../test/v13';
import { mockAwsFetch, type Call } from '../test/aws';
import {
  cloudFlowRoutes,
  cloudStatus,
  fakeFilterInfo,
  pathOf,
  queryOf,
  recordA,
  recordB,
  recordPage,
  recordsStatus,
  rrSeries,
  suggestWeb,
} from '../test/flowLogs';
import { FlowsPage } from './FlowsPage';

vi.mock('../components/flows/EChart', () => ({
  EChart: ({ testId }: { testId?: string }) => <div data-testid={testId} />,
}));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const storing = {
  ...cloudStatus,
  degraded: [],
  sources: [
    { ...cloudStatus.sources[0], raw_store: true },
    { ...cloudStatus.sources[0], id: 2, name: 'prod-cwl', raw_store: false },
  ],
};

let where = '';
function Probe() {
  const l = useLocation();
  useEffect(() => {
    where = `${l.pathname}${l.search}`;
  });
  return null;
}

function setup(
  opts: {
    status?: typeof cloudStatus;
    prefs?: Record<string, unknown>;
    records?: (url: string) => unknown;
    lang?: 'en' | 'he';
  } = {},
): Call[] {
  return mockAwsFetch((m, url, body) => {
    const p = pathOf(url);
    const qy = queryOf(url);
    if (m === 'GET' && p === '/api/setup/status')
      return { status: 200, body: { setup_required: false } };
    if (m === 'GET' && p === '/api/auth/me')
      return {
        status: 200,
        body: {
          user: { ...adminUser, language: opts.lang ?? 'en', preferences: opts.prefs ?? {} },
        },
      };
    if (m === 'PATCH' && p === '/api/auth/me/preferences')
      return {
        status: 200,
        body: {
          user: {
            ...adminUser,
            preferences: {
              ...(opts.prefs ?? {}),
              ...(body as { preferences: object }).preferences,
            },
          },
        },
      };
    if (m === 'GET' && p === '/api/settings/public')
      return { status: 200, body: { default_language: 'en', features: { cloud_traffic: true } } };
    if (m === 'GET' && p === '/api/flows/cloud/status')
      return { status: 200, body: opts.status ?? cloudStatus };
    if (m === 'GET' && p === '/api/flows/search/records/status' && queryOf(url).source === 'cloud')
      // the boundary is 72 h before now (a fixed date fell inside the 7-day range once enough days passed)
      return {
        status: 200,
        body: { ...recordsStatus, boundary: new Date(Date.now() - 72 * 3_600_000).toISOString() },
      };
    if (m === 'GET' && p === '/api/flows/search/records' && queryOf(url).source === 'cloud')
      return {
        status: 200,
        body: opts.records ? opts.records(url) : recordPage(qy.filter ?? ''),
      };
    if (m === 'GET' && p === '/api/flows/cloud/rr') return { status: 200, body: rrSeries() };
    if (m === 'GET' && p === '/api/flows/search/suggest' && queryOf(url).source === 'cloud')
      return {
        status: 200,
        body: qy.q === 'web' ? suggestWeb : { ...suggestWeb, field: qy.field, items: [] },
      };
    if (
      m === 'GET' &&
      p === '/api/flows/search/filter' &&
      queryOf(url).source === 'cloud' &&
      qy.filter === 'instance = web'
    )
      return {
        status: 422,
        body: {
          error: {
            code: 'filter_invalid',
            message: 'ambiguous',
            details: [
              {
                code: 'ambiguous_name',
                message: "Name 'web' matches 2 instances",
                start: 11,
                end: 14,
                field: 'instance',
                expected: null,
                suggestion: null,
                hint: null,
                setting: null,
                candidates: suggestWeb.items.slice(0, 2).map((x) => ({
                  kind: 'instance',
                  id: x.id,
                  name: x.label,
                  account_id: '123456789010',
                  region: 'eu-west-1',
                  vpc_id: null,
                  subnet_id: null,
                  detail: x.detail,
                })),
              },
            ],
          },
        },
      };
    if (m === 'POST' && p === '/api/operations/estimate')
      return { status: 200, body: { rows: 2, direct: true, direct_max: 100_000 } };
    const c = cloudFlowRoutes(m, url, body);
    if (c) return c;
    if (m === 'GET' && p.startsWith('/api/flows/'))
      return {
        status: 200,
        body: {
          since: '',
          until: '',
          source: 'minute',
          total_bytes: 0,
          other_bytes: 0,
          items: [],
          bucket_s: 60,
          interface: null,
          series: [],
        },
      };
    return undefined;
  });
}

const page = (url = '/flows') =>
  render(
    <Wrap auth initialEntries={[url]}>
      <FlowsPage />
      <Probe />
    </Wrap>,
  );

const withFilter = (calls: Call[], path: string, filter: string) =>
  calls.some((c) => pathOf(c.url) === path && queryOf(c.url).filter === filter);

const input = () => screen.getByTestId('filter-input') as HTMLInputElement;
const typeAndEnter = (v: string) => {
  fireEvent.change(input(), { target: { value: v } });
  fireEvent.keyDown(input(), { key: 'Enter' });
};

describe('[1.10.0 search] B: the Flows search bar (AWS scope)', () => {
  it('no filter: the bar replaces the cascading selects (Action stays); requests are today’s', async () => {
    const calls = setup();
    page();
    expect(await screen.findByTestId('flow-search')).toBeInTheDocument();
    expect(screen.queryByTestId('cloud-filters')).toBeNull();
    expect(screen.queryByTestId('cloud-filter-vpc')).toBeNull();
    expect(screen.getByTestId('cloud-action')).toBeInTheDocument();
    expect(input().placeholder).toBe('Filter, e.g. instance = web-1 AND port = 443');
    await within(await screen.findByTestId('chart-talkers')).findByText('10.0.1.10');
    expect(calls.some((c) => 'filter' in queryOf(c.url))).toBe(false);
    // no source stores records: no records table, no records request, no export
    expect(screen.queryByTestId('flow-records')).toBeNull();
    expect(calls.some((c) => c.url.includes('/flows/cloud/records'))).toBe(false);
    expect(screen.queryByTestId('records-export')).toBeNull();
  });

  it('the URL carries the filter: every view of the page is asked with it (shareable link)', async () => {
    const calls = setup();
    page('/flows?scope=cloud&q=instance%20%3D%20web-1&range=24h');
    const chip = await screen.findByText('instance = web-1', { selector: 'button' });
    expect(chip).toBeInTheDocument();
    for (const path of [
      '/api/flows/top/talkers',
      '/api/flows/top/applications',
      '/api/flows/top/conversations',
      '/api/flows/series',
      '/api/flows/cloud/breakdown',
    ])
      await waitFor(() => expect(withFilter(calls, path, 'instance = web-1'), path).toBe(true));
    const tq = queryOf(calls.find((c) => pathOf(c.url) === '/api/flows/top/talkers')!.url);
    expect(Date.parse(tq.until!) - Date.parse(tq.since!)).toBe(86_400_000);
    // never the legacy parameters together with filter
    expect(calls.some((c) => queryOf(c.url).filter && queryOf(c.url).vpc_id)).toBe(false);
    // the stored scope preference is untouched by scope=cloud in the URL
    expect(calls.some((c) => c.method === 'PATCH')).toBe(false);
  });

  it('free text: an error marks exactly the characters (code points → UTF-16), nothing is applied', async () => {
    const calls = setup();
    page();
    await screen.findByTestId('flow-search');
    typeAndEnter('instance = web-1 AND prt = 1');
    const err = await screen.findByTestId('filter-error');
    expect(within(err).getByTestId('filter-error-mark').textContent).toBe('prt');
    expect(err.textContent).toContain('Unknown field. Did you mean port?');
    expect(input().getAttribute('aria-invalid')).toBe('true');
    expect(input().selectionStart).toBe(21);
    expect(input().selectionEnd).toBe(24);
    expect(where).not.toContain('q=');
    expect(
      calls.some((c) => queryOf(c.url).filter?.includes('prt') && !c.url.includes('/filter')),
    ).toBe(false);
    // fixed and applied
    typeAndEnter('instance = web-1 AND port = 1');
    await waitFor(() => expect(where).toContain('q=instance'));
    expect(screen.queryByTestId('filter-error')).toBeNull();
  });

  it('an ambiguous name lists its candidates as buttons; choosing one applies its id', async () => {
    const calls = setup();
    page();
    await screen.findByTestId('flow-search');
    typeAndEnter('instance = web');
    const cands = await screen.findByTestId('filter-candidates');
    fireEvent.click(within(cands).getByText(/Use i-0aaaaaaaaaaaaaaa2/));
    await waitFor(() =>
      expect(withFilter(calls, '/api/flows/top/talkers', 'instance = i-0aaaaaaaaaaaaaaa2')).toBe(
        true,
      ),
    );
    // the chip shows the name, the id in its tooltip
    const chip = await screen.findByText('instance = web-2', { selector: 'button' });
    expect(chip.closest('li')!.getAttribute('title')).toBe('i-0aaaaaaaaaaaaaaa2');
  });

  it('autocomplete over everything: web → web-1, web-2, Subnet web-a; keyboard picks a chip', async () => {
    const calls = setup();
    page();
    await screen.findByTestId('flow-search');
    fireEvent.change(input(), { target: { value: 'web' } });
    const list = await screen.findByRole('listbox', {}, { timeout: 2000 });
    const opts = within(list).getAllByRole('option');
    expect(opts.map((o) => o.textContent)).toEqual([
      'Instanceweb-1i-0aaaaaaaaaaaaaaa1 · 10.0.1.10 · subnet web-a · eu-west-1',
      'Instanceweb-2i-0aaaaaaaaaaaaaaa2 · 10.0.1.11 · subnet web-a · eu-west-1',
      'Subnetweb-asubnet-0123456789abcdef1 · 10.0.1.0/24 · vpc prod',
    ]);
    expect(input().getAttribute('aria-expanded')).toBe('true');
    // QA: the name keeps its width; only the id / detail truncates (390 px, RTL)
    const label = within(opts[0]).getByTestId('suggest-label');
    const detail = within(opts[0]).getByTestId('suggest-detail');
    expect(label.textContent).toBe('web-1');
    expect(label.className).toContain('shrink-0');
    expect(label.className).not.toContain('min-w-0');
    expect(detail.className).toContain('truncate');
    expect(detail.className).toContain('flex-1');
    expect(opts[0].getAttribute('title')).toBe(
      'web-1 · i-0aaaaaaaaaaaaaaa1 · 10.0.1.10 · subnet web-a · eu-west-1',
    );
    fireEvent.keyDown(input(), { key: 'ArrowDown' });
    fireEvent.keyDown(input(), { key: 'ArrowDown' });
    expect(input().getAttribute('aria-activedescendant')).toBe(opts[1].id);
    fireEvent.keyDown(input(), { key: 'Enter' });
    await waitFor(() =>
      expect(withFilter(calls, '/api/flows/top/talkers', 'instance = i-0aaaaaaaaaaaaaaa2')).toBe(
        true,
      ),
    );
    expect(await screen.findByText('instance = web-2', { selector: 'button' })).toBeInTheDocument();
    expect(input().value).toBe('');
    // Backspace in the empty input removes the last chip
    fireEvent.keyDown(input(), { key: 'Backspace' });
    await waitFor(() => expect(where).not.toContain('q='));
  });

  it('Add filter: field list (names + descriptions) → value → chip; NOT; ✕ removes', async () => {
    const calls = setup();
    page();
    await screen.findByTestId('flow-search');
    fireEvent.click(screen.getByTestId('filter-add'));
    const panel = await screen.findByTestId('filter-add-panel');
    expect(panel.textContent).toContain('Port (either side)');
    expect(panel.textContent).toContain('0–65535 or a range a-b');
    fireEvent.click(within(panel).getByText('Port (either side)'));
    const v = await within(panel).findByTestId('filter-add-value');
    fireEvent.change(v, { target: { value: '3343' } });
    fireEvent.keyDown(v, { key: 'Enter' });
    await waitFor(() => expect(withFilter(calls, '/api/flows/series', 'port = 3343')).toBe(true));
    // a second one, excluded
    fireEvent.click(screen.getByTestId('filter-add'));
    fireEvent.click(within(await screen.findByTestId('filter-add-panel')).getByText('Protocol'));
    fireEvent.change(screen.getByTestId('filter-add-value'), { target: { value: 'udp' } });
    fireEvent.click(screen.getByLabelText('Exclude'));
    fireEvent.click(screen.getByText('Add', { selector: 'button' }));
    await waitFor(() =>
      expect(withFilter(calls, '/api/flows/series', 'port = 3343 AND NOT protocol = udp')).toBe(
        true,
      ),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Remove port = 3343' }));
    await waitFor(() =>
      expect(withFilter(calls, '/api/flows/series', 'NOT protocol = udp')).toBe(true),
    );
  });

  it('an action term sends action=all and turns the Action control off', async () => {
    const calls = setup();
    page('/flows?q=subnet%20%3D%20web-a%20AND%20action%20%3D%20REJECT');
    expect(await screen.findByTestId('action-in-filter')).toBeInTheDocument();
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            pathOf(c.url) === '/api/flows/top/talkers' &&
            queryOf(c.url).action === 'all' &&
            queryOf(c.url).filter === 'subnet = web-a AND action = REJECT',
        ),
      ).toBe(true),
    );
  });

  it('custom range: since / until in the URL and in every request', async () => {
    const calls = setup();
    page();
    await screen.findByTestId('flow-search');
    fireEvent.click(within(screen.getByTestId('cloud-range')).getByText('Custom'));
    fireEvent.change(screen.getByTestId('range-since'), { target: { value: '2026-12-10T14:10' } });
    fireEvent.change(screen.getByTestId('range-until'), { target: { value: '2026-12-10T14:25' } });
    fireEvent.click(screen.getByTestId('range-apply'));
    await waitFor(() => expect(where).toContain('range=custom'));
    const since = new Date('2026-12-10T14:10').toISOString();
    await waitFor(() =>
      expect(
        calls.some(
          (c) => pathOf(c.url) === '/api/flows/top/talkers' && queryOf(c.url).since === since,
        ),
      ).toBe(true),
    );
  });

  it('Copy link copies the page URL with the filter', async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    setup();
    page('/flows?q=port%20%3D%203343&range=24h');
    fireEvent.click(await screen.findByTestId('copy-link'));
    expect(writeText).toHaveBeenCalledWith(
      `${window.location.origin}/flows?q=port+%3D+3343&range=24h`,
    );
  });
});

describe('[1.10.0 search] B: the records table and clicks from the tables', () => {
  it('shown when a source stores records; "ip (name)"; click adds, Alt-click excludes', async () => {
    const calls = setup({ status: storing });
    page('/flows?q=port%20%3D%203343');
    const table = await screen.findByTestId('flow-records');
    await within(table).findAllByText('10.0.2.40 (sql-node-2)');
    const rq = queryOf(
      calls.find(
        (c) => pathOf(c.url) === '/api/flows/search/records' && queryOf(c.url).source === 'cloud',
      )!.url,
    );
    expect(rq).toMatchObject({
      filter: 'port = 3343',
      action: 'accept',
      order: 'desc',
      limit: '100',
    });
    expect(rq.since && rq.until).toBeTruthy();
    expect(table.querySelectorAll('thead th')[1].textContent).toBe('Time');
    expect(
      Array.from(table.querySelectorAll('thead th'))
        .slice(1)
        .map((h) => h.textContent),
    ).toEqual(['Time', 'Source', 'Destination', 'Ports', 'Protocol', 'Action', 'Packets', 'Bytes']);
    const row = table.querySelector(`tr[data-record="${recordA.id}"]`) as HTMLElement;
    fireEvent.click(within(row).getByTestId('rec-src'));
    await waitFor(() =>
      expect(where).toContain(encodeURIComponent('src_ip = 10.0.2.40').replace(/%20/g, '+')),
    );
    await waitFor(() =>
      expect(
        withFilter(calls, '/api/flows/search/records', 'port = 3343 AND src_ip = 10.0.2.40'),
      ).toBe(true),
    );
    const row2 = (await screen.findByTestId('flow-records')).querySelector(
      `tr[data-record="${recordB.id}"]`,
    ) as HTMLElement;
    fireEvent.click(within(row2).getByTestId('rec-dst'), { altKey: true });
    await waitFor(() =>
      expect(
        withFilter(
          calls,
          '/api/flows/top/talkers',
          'port = 3343 AND src_ip = 10.0.2.40 AND NOT dst_ip = 10.0.2.40',
        ),
      ).toBe(true),
    );
  });

  it('keyboard: Enter on a value opens "Add to filter" / "Exclude"', async () => {
    const calls = setup({ status: storing });
    page('/flows?q=port%20%3D%203343');
    const table = await screen.findByTestId('flow-records');
    const v = (await within(table).findAllByTestId('rec-action'))[0];
    fireEvent.keyDown(v, { key: 'Enter' });
    const menu = await screen.findByRole('menu');
    const items = within(menu).getAllByRole('menuitem');
    expect(items.map((x) => x.textContent)).toEqual(['Add to filter', 'Exclude']);
    expect(document.activeElement).toBe(items[0]);
    fireEvent.click(items[1]);
    await waitFor(() =>
      expect(withFilter(calls, '/api/flows/series', 'port = 3343 AND NOT action = ACCEPT')).toBe(
        true,
      ),
    );
  });

  it('a row expands to its details; Load more sends the cursor; the order toggles', async () => {
    const calls = setup({
      status: storing,
      records: (url) =>
        queryOf(url).cursor
          ? recordPage('', [{ ...recordA, id: '1' }])
          : recordPage('', [recordA, recordB], { has_more: true, next_cursor: 'eyJ0Ijo' }),
    });
    page('/flows?q=port%20%3D%203343');
    const table = await screen.findByTestId('flow-records');
    await within(table).findAllByText('10.0.2.40 (sql-node-2)');
    fireEvent.click(within(table).getAllByRole('button', { name: 'Details' })[0]);
    const det = table.querySelector(`tr[data-record-detail="${recordA.id}"]`) as HTMLElement;
    expect(det.textContent).toContain('db-a (subnet-0123456789abcdef0)');
    expect(det.textContent).toContain('sql-node-2 (i-0123456789abcdef0)');
    expect(det.textContent).toContain('central-logs');
    fireEvent.click(screen.getByTestId('records-more'));
    await waitFor(() => expect(calls.some((c) => queryOf(c.url).cursor === 'eyJ0Ijo')).toBe(true));
    fireEvent.click(screen.getByTestId('records-order'));
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            pathOf(c.url) === '/api/flows/search/records' &&
            queryOf(c.url).source === 'cloud' &&
            queryOf(c.url).order === 'asc',
        ),
      ).toBe(true),
    );
  });

  it('empty states name the reason: outside the retention / no match', async () => {
    setup({
      status: storing,
      records: () =>
        recordPage('', [], {
          records_since: '2026-12-10T15:00:00Z',
          until: '2026-12-10T14:00:00Z',
          clipped: true,
        }),
    });
    page('/flows?q=port%20%3D%201');
    const e = await screen.findByTestId('records-empty');
    expect(e.getAttribute('data-reason')).toBe('outside');
    expect(e.textContent).toBe('The range is older than the stored records (kept 72 hours).');
  });

  it('CSV export: direct link with the same parameters', async () => {
    setup({ status: storing });
    page('/flows?q=port%20%3D%203343&range=24h');
    const ex = await screen.findByTestId('records-export');
    const a = await waitFor(() => {
      const x = ex.querySelector('a[href*="records.csv"]') as HTMLAnchorElement | null;
      expect(x).toBeTruthy();
      return x!;
    });
    expect(pathOf(a.getAttribute('href')!)).toBe('/api/flows/search/records.csv');
    expect(queryOf(a.getAttribute('href')!).source).toBe('cloud');
    const q = queryOf(a.getAttribute('href')!);
    expect(q).toMatchObject({ filter: 'port = 3343', action: 'accept' });
    expect(Date.parse(q.until!) - Date.parse(q.since!)).toBe(86_400_000);
    expect(q.order).toBeUndefined();
    expect(q.cursor).toBeUndefined();
  });

  it('a talker click adds the address by the side shown; a breakdown row Alt-click excludes', async () => {
    const calls = setup();
    page();
    const talkers = await screen.findByTestId('chart-talkers');
    fireEvent.click(await within(talkers).findByText('10.0.1.10'));
    await waitFor(() =>
      expect(withFilter(calls, '/api/flows/series', 'ip = 10.0.1.10')).toBe(true),
    );
    const row = await screen.findByText('vpc-0a1b2c3d4e5f67890', { selector: 'button' });
    fireEvent.click(row, { altKey: true });
    await waitFor(() =>
      expect(
        withFilter(
          calls,
          '/api/flows/series',
          'ip = 10.0.1.10 AND NOT vpc = vpc-0a1b2c3d4e5f67890',
        ),
      ).toBe(true),
    );
  });
});

describe('[1.10.0 search] B: limits panel, boundary, not searched', () => {
  it('the seven texts, the lag, sources not searched; the beyond-retention boundary is marked', async () => {
    setup({ status: storing });
    page('/flows?q=port%20%3D%203343&range=7d');
    fireEvent.click(await screen.findByTestId('limits-link'));
    const panel = screen.getByTestId('flow-limits') as HTMLDetailsElement;
    await waitFor(() => expect(panel.open).toBe(true));
    await waitFor(() => expect(panel.querySelector('[data-limit="boundary"]')).toBeTruthy());
    for (const k of [
      'windows',
      'content',
      'cloud',
      'lag',
      'missing',
      'boundary',
      'names',
      'notSearched',
    ])
      expect(panel.querySelector(`[data-limit="${k}"]`), k).toBeTruthy();
    expect(panel.querySelector('[data-limit="lag"]')!.textContent).toContain('Lag now: 7 min.');
    expect(panel.querySelector('[data-limit="notSearched"]')!.textContent).toBe(
      'Not searched (records not stored): prod-cwl.',
    );
    // records basis (port is not a summary filter), 7 days > 72 h: the boundary
    const b = await screen.findByTestId('records-boundary');
    expect(b.textContent).toContain('Records are kept 72 hours.');
    expect(await screen.findByTestId('records-not-searched')).toBeInTheDocument();
  });

  it('a summary filter (VPC) has no boundary; no source storing → the store notice for a records filter', async () => {
    setup({ status: storing });
    const r = page(`/flows?q=vpc%20%3D%20vpc-0a1b2c3d4e5f67890&range=7d`);
    await screen.findByText('vpc = vpc-0a1b2c3d4e5f67890', { selector: 'button' });
    expect(screen.queryByTestId('records-boundary')).toBeNull();
    r.unmount();
    setup();
    page('/flows?q=port%20%3D%203343');
    expect(await screen.findByTestId('records-none')).toBeInTheDocument();
  });
});

describe('[1.10.0 search] B: saved filters (account preferences)', () => {
  it('save by name, list, apply, rename, delete', async () => {
    const calls = setup();
    page('/flows?q=port%20%3D%203343');
    await screen.findByText('port = 3343', { selector: 'button' });
    fireEvent.click(screen.getByTestId('saved-open'));
    const dlg = await screen.findByTestId('saved-filters');
    fireEvent.change(within(dlg).getByTestId('saved-name'), {
      target: { value: 'heartbeat of cluster-sql' },
    });
    fireEvent.click(within(dlg).getByTestId('saved-save'));
    expect(await within(dlg).findByText('heartbeat of cluster-sql')).toBeInTheDocument();
    await waitFor(
      () =>
        expect(calls.filter((c) => c.method === 'PATCH').at(-1)?.body).toEqual({
          preferences: {
            flows_saved_filters: [{ name: 'heartbeat of cluster-sql', expr: 'port = 3343' }],
          },
        }),
      { timeout: 2000 },
    );
  });

  it('coordinator: over the 32 KiB preferences the save is refused with the limit named; nothing is sent', async () => {
    const big = { 'table.devices': { hidden: ['x'.repeat(32 * 1024 - 300)] } };
    const calls = setup({ prefs: big });
    page('/flows?q=port%20%3D%203343');
    await screen.findByText('port = 3343', { selector: 'button' });
    fireEvent.click(screen.getByTestId('saved-open'));
    const dlg = await screen.findByTestId('saved-filters');
    fireEvent.change(within(dlg).getByTestId('saved-name'), {
      target: { value: 'א'.repeat(60) },
    });
    fireEvent.click(within(dlg).getByTestId('saved-save'));
    const err = await within(dlg).findByTestId('saved-error');
    expect(err.textContent).toContain('your account preferences hold at most 32 KiB');
    expect(within(dlg).queryByTestId('saved-list')).toBeNull();
    await act(async () => {
      await new Promise((r) => setTimeout(r, 500));
    });
    expect(calls.some((c) => c.method === 'PATCH')).toBe(false);
  });

  it('an invalid saved filter is listed with its error and can still be opened', async () => {
    setup({
      prefs: {
        flows_saved_filters: [
          { name: 'broken', expr: 'instance = web-1 AND prt = 1' },
          { name: 'ok', expr: 'port = 53' },
        ],
      },
    });
    page();
    fireEvent.click(await screen.findByTestId('saved-open'));
    const dlg = await screen.findByTestId('saved-filters');
    const broken = await waitFor(() => {
      const x = dlg.querySelector('[data-saved="broken"]') as HTMLElement;
      expect(x.getAttribute('data-invalid')).toBe('true');
      return x;
    });
    expect(within(broken).getByTestId('saved-invalid').textContent).toContain('Unknown field');
    expect(dlg.querySelector('[data-saved="ok"]')!.getAttribute('data-invalid')).toBe('false');
    fireEvent.click(within(broken).getByText('Open to fix'));
    // the URL takes it; the bar shows the error marked
    const err = await screen.findByTestId('filter-error');
    expect(within(err).getByTestId('filter-error-mark').textContent).toBe('prt');
  });
});

describe('[1.10.0 search] B: Hebrew (primary, RTL)', () => {
  it('the bar, the records columns and the limits title', async () => {
    await i18n.changeLanguage('he');
    try {
      setup({ status: storing, lang: 'he' });
      page('/flows?q=port%20%3D%203343');
      await screen.findByTestId('flow-search');
      await waitFor(() => expect(i18n.language).toBe('he'));
      expect(input().placeholder).toBe('סינון, למשל instance = web-1 AND port = 443');
      expect(input().getAttribute('dir')).toBe('ltr');
      expect(screen.getByTestId('filter-add').textContent).toContain('הוספת סינון');
      expect(screen.getByTestId('saved-open').textContent).toBe('סינונים שמורים');
      expect(screen.getByTestId('copy-link').textContent).toContain('העתקת קישור');
      const table = await screen.findByTestId('flow-records');
      await within(table).findAllByText('10.0.2.40 (sql-node-2)');
      expect(
        Array.from(table.querySelectorAll('thead th'))
          .slice(1)
          .map((h) => h.textContent),
      ).toEqual(['זמן', 'מקור', 'יעד', 'פורטים', 'פרוטוקול', 'פעולה', 'מנות', 'בתים']);
      expect(screen.getByTestId('limits-link').textContent).toBe(
        'מה יומני הזרימה יכולים לספר ומה לא',
      );
      expect(fakeFilterInfo('x').expr).toBe('x');
    } finally {
      await i18n.changeLanguage('en');
    }
  });
});
