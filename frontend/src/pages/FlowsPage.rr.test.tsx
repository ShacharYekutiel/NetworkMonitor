// [1.10.0 search] C: requests vs replies, the 3343 case (architecture § 15.2.28 / 15.2.29) — against
// the frozen api.md `GET /api/flows/cloud/rr` shape with a mocked fetch.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useEffect } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useLocation } from 'react-router';
import i18n from '../i18n';
import { adminUser, Wrap } from '../test/v13';
import { mockAwsFetch, type Call } from '../test/aws';
import {
  cloudFlowRoutes,
  cloudStatus,
  pathOf,
  queryOf,
  recordPage,
  recordsStatus,
  rrSeries,
} from '../test/flowLogs';
import type { RrSeries } from '../api/types';
import { FlowsPage } from './FlowsPage';

vi.mock('../components/flows/EChart', () => ({
  EChart: ({ testId }: { testId?: string }) => <div data-testid={testId} />,
}));

afterEach(() => vi.unstubAllGlobals());

const storing = {
  ...cloudStatus,
  degraded: [],
  sources: [{ ...cloudStatus.sources[0], raw_store: true }],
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
  opts: { status?: typeof cloudStatus; rr?: (url: string) => RrSeries; lang?: 'en' | 'he' } = {},
): Call[] {
  return mockAwsFetch((m, url, body) => {
    const p = pathOf(url);
    if (m === 'GET' && p === '/api/setup/status')
      return { status: 200, body: { setup_required: false } };
    if (m === 'GET' && p === '/api/auth/me')
      return {
        status: 200,
        body: { user: { ...adminUser, language: opts.lang ?? 'en', preferences: {} } },
      };
    if (m === 'GET' && p === '/api/settings/public')
      return { status: 200, body: { default_language: 'en', features: { cloud_traffic: true } } };
    if (m === 'GET' && p === '/api/flows/cloud/status')
      return { status: 200, body: opts.status ?? storing };
    if (m === 'GET' && p === '/api/flows/search/records/status' && queryOf(url).source === 'cloud')
      return { status: 200, body: recordsStatus };
    if (m === 'GET' && p === '/api/flows/search/records' && queryOf(url).source === 'cloud')
      return { status: 200, body: recordPage(queryOf(url).filter ?? '') };
    if (m === 'GET' && p === '/api/flows/cloud/rr')
      return { status: 200, body: opts.rr ? opts.rr(url) : rrSeries() };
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

const page = (url: string) =>
  render(
    <Wrap auth initialEntries={[url]}>
      <FlowsPage />
      <Probe />
    </Wrap>,
  );
const Q = '/flows?q=port%20%3D%203343%20AND%20instance%20%3D%20sql-node-2&range=24h';
const rrCalls = (calls: Call[]) => calls.filter((c) => pathOf(c.url) === '/api/flows/cloud/rr');

describe('[1.10.0 search] C: requests vs replies (the 3343 case)', () => {
  it('appears for one port, above the records table; the red window reads in words, with glyph', async () => {
    const calls = setup();
    page(Q);
    const card = await screen.findByTestId('flow-rr');
    const span = await within(card).findByTestId('rr-span');
    expect(span.textContent).toContain('Received 900 packets, sent 560 replies (62%)');
    expect(span.textContent).toContain('Unanswered');
    expect(span.querySelector('svg')).toBeTruthy(); // glyph, not colour alone
    // above the records table
    const table = await screen.findByTestId('flow-records');
    expect(card.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const rq = queryOf(rrCalls(calls)[0].url);
    expect(rq).toMatchObject({
      filter: 'port = 3343 AND instance = sql-node-2',
      orientation: 'auto',
    });
    expect(Date.parse(rq.until!) - Date.parse(rq.since!)).toBe(86_400_000);
    // which side is the requests and the service
    expect(within(card).getByTestId('rr-side').textContent).toContain(
      'Requests: in (into the ENI); service port 3343 udp',
    );
    const legend = within(card).getByTestId('rr-legend');
    expect(legend.textContent).toContain('Requests (in)');
    expect(legend.textContent).toContain('Replies (out)');
    // the chart: 15 red buckets, one missing bucket (never red), pending at the right edge
    const chart = within(card).getByTestId('rr-chart');
    expect(chart.querySelectorAll('[data-rr-state="red"]')).toHaveLength(15);
    expect(chart.querySelectorAll('[data-rr-state="missing"]')).toHaveLength(1);
    expect(chart.querySelectorAll('[data-rr-state="pending"]')).toHaveLength(3);
    expect(
      chart.querySelector('[data-t="2026-12-10T14:30:00.000Z"]')!.getAttribute('data-rr-state'),
    ).toBe('missing');
    expect(within(card).getByTestId('rr-missing').textContent).toContain(
      'Missing data (AWS: NODATA)',
    );
    expect(within(card).getByTestId('rr-pending').textContent).toContain(
      'Not delivered by AWS yet',
    );
    // no TCP flags in the format: no SYN line
    expect(within(card).queryByTestId('rr-syn')).toBeNull();
    expect(legend.querySelector('[data-legend="syn"]')).toBeNull();
  });

  it('a click on the red window opens its records: custom range, requests and replies', async () => {
    const calls = setup();
    page(Q);
    fireEvent.click(await screen.findByTestId('rr-span'));
    await waitFor(() => expect(where).toContain('range=custom'));
    expect(where).toContain('since=2026-12-10T14%3A10%3A00Z');
    expect(where).toContain('until=2026-12-10T14%3A25%3A00Z');
    expect(where).toContain('sym=1');
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            pathOf(c.url) === '/api/flows/search/records' &&
            queryOf(c.url).source === 'cloud' &&
            queryOf(c.url).symmetric === 'true' &&
            queryOf(c.url).since === '2026-12-10T14:10:00.000Z' &&
            queryOf(c.url).until === '2026-12-10T14:25:00.000Z',
        ),
      ).toBe(true),
    );
    expect(await screen.findByTestId('records-symmetric')).toBeInTheDocument();
  });

  it('a chart bucket opens that minute; the orientation swap goes to the URL (rr=out)', async () => {
    const calls = setup({
      rr: (url) =>
        queryOf(url).orientation === 'out'
          ? rrSeries({ orientation: 'out', orientation_source: 'request' })
          : rrSeries(),
    });
    page(Q);
    const card = await screen.findByTestId('flow-rr');
    const chart = await within(card).findByTestId('rr-chart');
    fireEvent.click(chart.querySelector('[data-t="2026-12-10T14:12:00.000Z"]')!);
    await waitFor(() => expect(where).toContain('until=2026-12-10T14%3A13%3A00.000Z'));
    fireEvent.click(within(await screen.findByTestId('flow-rr')).getByTestId('rr-swap'));
    await waitFor(() => expect(where).toContain('rr=out'));
    await waitFor(() =>
      expect(rrCalls(calls).some((c) => queryOf(c.url).orientation === 'out')).toBe(true),
    );
    const legend = await screen.findByTestId('rr-legend');
    await waitFor(() => expect(legend.textContent).toContain('Requests (out)'));
    expect(screen.getByTestId('rr-side').textContent).toContain('(chosen here)');
  });

  it('TCP flags: SYN without SYN-ACK is listed and marked; it does not change the red state', async () => {
    setup({ rr: () => rrSeries({}, true) });
    page(Q);
    const card = await screen.findByTestId('flow-rr');
    const syn = await within(card).findByTestId('rr-syn');
    expect(syn.textContent).toContain('3 connection attempts (SYN) without SYN-ACK');
    expect(card.querySelector('[data-rr-syn="2026-12-10T14:05:00.000Z"]')).toBeTruthy();
    expect(within(card).getByTestId('rr-legend').textContent).toContain('SYN without SYN-ACK');
    expect(card.querySelectorAll('[data-rr-state="red"]')).toHaveLength(15);
  });

  it('the card links to the limits panel (windows, content, cloud side, lag, names)', async () => {
    setup();
    page(Q);
    fireEvent.click(await screen.findByTestId('rr-limits-link'));
    const panel = screen.getByTestId('flow-limits') as HTMLDetailsElement;
    await waitFor(() => expect(panel.open).toBe(true));
    for (const k of ['windows', 'content', 'cloud', 'lag', 'names'])
      expect(panel.querySelector(`[data-limit="${k}"]`), k).toBeTruthy();
  });

  it('not narrow enough: a short hint and no request; a summary filter: nothing', async () => {
    const calls = setup();
    const r = page('/flows?q=instance%20%3D%20sql-node-2');
    expect(await screen.findByTestId('rr-hint')).toBeInTheDocument();
    expect(screen.queryByTestId('flow-rr')).toBeNull();
    r.unmount();
    page('/flows?q=vpc%20%3D%20vpc-0a1b2c3d4e5f67890');
    await screen.findByText('vpc = vpc-0a1b2c3d4e5f67890', { selector: 'button' });
    expect(screen.queryByTestId('rr-hint')).toBeNull();
    expect(screen.queryByTestId('flow-rr')).toBeNull();
    expect(rrCalls(calls)).toHaveLength(0);
  });

  it('no source stores records: nothing changes from B (no card, no request)', async () => {
    const calls = setup({ status: cloudStatus });
    page(Q);
    expect(await screen.findByTestId('records-none')).toBeInTheDocument();
    expect(screen.queryByTestId('flow-rr')).toBeNull();
    expect(screen.queryByTestId('rr-hint')).toBeNull();
    expect(rrCalls(calls)).toHaveLength(0);
  });

  it('no requests in the range: says so; all answered: says so', async () => {
    setup({
      rr: () =>
        rrSeries({
          spans: [],
          pending_from: null,
          points: rrSeries().points.map((p) => ({ ...p, state: 'ok' as const, rep_packets: 60 })),
        }),
    });
    page(Q);
    expect(await screen.findByTestId('rr-all-ok')).toBeInTheDocument();
    expect(screen.queryByTestId('rr-span')).toBeNull();
  });

  it('Hebrew: the red window, the legend and the hint', async () => {
    await i18n.changeLanguage('he');
    try {
      setup({ lang: 'he' });
      page(Q);
      const span = await screen.findByTestId('rr-span');
      await waitFor(() => expect(i18n.language).toBe('he'));
      expect(span.textContent).toContain('התקבלו 900 מנות, נשלחו 560 תשובות (62%)');
      expect(span.textContent).toContain('ללא מענה');
      expect(screen.getByTestId('rr-legend').textContent).toContain('בקשות (in)');
      expect(screen.getByTestId('rr-missing').textContent).toContain('חסרים נתונים (AWS: NODATA)');
      expect(screen.getByText('בקשות מול תשובות')).toBeInTheDocument();
    } finally {
      await i18n.changeLanguage('en');
    }
  });
});
