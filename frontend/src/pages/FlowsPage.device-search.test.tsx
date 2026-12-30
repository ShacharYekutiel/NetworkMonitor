// [1.10.0 search, on-prem] The Flows page's search in the device scope (NetFlow / IPFIX / sFlow;
// architecture § 15.2.34): without `q` every request is today's (no `filter`, no search call); with
// `q` the same views are asked with `filter`, the conversation rows table, the notices and the
// limits panel appear; values add themselves; saved filters keep the scopes apart — against the
// api.md "[1.10.0 search] On-prem flows" shapes with a mocked fetch.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useEffect } from 'react';
import { useLocation } from 'react-router';
import '../i18n';
import { adminUser, Wrap } from '../test/v13';
import { mockAwsFetch, type Call } from '../test/aws';
import { fakeFilterInfo, pathOf, queryOf } from '../test/flowLogs';
import type { DeviceFlowRecord, FilterInfo } from '../api/types';
import { FlowsPage } from './FlowsPage';

// inside the 24 h range the tests open, whatever the date they run on (a fixed date fell outside it
// one day later: CI af0169e1)
const BOUNDARY = new Date(Date.now() - 12 * 3_600_000).toISOString().replace(/\.\d{3}Z$/, 'Z');

vi.mock('../components/flows/EChart', () => ({
  EChart: ({ testId }: { testId?: string }) => <div data-testid={testId} />,
}));

afterEach(() => vi.unstubAllGlobals());

let where = '';
function Probe() {
  const l = useLocation();
  useEffect(() => {
    where = `${l.pathname}${l.search}`;
  });
  return null;
}

const row: DeviceFlowRecord = {
  id: '2026-12-11T10:00:00+00:00|4|1|3|10.0.0.1|8.8.8.8|17|0|53',
  time: '2026-12-11T10:00:00Z',
  exporter_id: 4,
  exporter_address: '10.0.0.254',
  device_id: 7,
  device_name: 'core-sw',
  in_if: 1,
  in_if_name: 'Gi0/1',
  out_if: 3,
  out_if_name: 'ifIndex 3',
  src_ip: '10.0.0.1',
  src_name: 'pc-1',
  src_port: 0,
  dst_ip: '8.8.8.8',
  dst_name: null,
  dst_port: 53,
  protocol: 17,
  protocol_name: 'udp',
  service: 'dns',
  packets: 1,
  bytes: 100,
  flows: 1,
};

function deviceInfo(expr: string): FilterInfo {
  const i = fakeFilterInfo(expr);
  return {
    ...i,
    coarse: null,
    rr: { eligible: false, kind: null, port: null, protocol: null, reason: 'scope' },
  };
}

function setup(prefs: Record<string, unknown> = {}, searchOn = true): Call[] {
  return mockAwsFetch((m, url, body) => {
    const p = pathOf(url);
    const qy = queryOf(url);
    if (m === 'GET' && p === '/api/setup/status')
      return { status: 200, body: { setup_required: false } };
    if (m === 'GET' && p === '/api/auth/me')
      return { status: 200, body: { user: { ...adminUser, preferences: prefs } } };
    if (m === 'PATCH' && p === '/api/auth/me/preferences')
      return {
        status: 200,
        body: {
          user: {
            ...adminUser,
            preferences: { ...prefs, ...(body as { preferences: object }).preferences },
          },
        },
      };
    if (m === 'GET' && p === '/api/settings/public')
      return {
        status: 200,
        body: {
          default_language: 'en',
          features: { flows: true },
          ...(searchOn ? { flows_device_search: true } : {}),
        },
      };
    if (m === 'GET' && p === '/api/flows/exporters') return { status: 200, body: { items: [] } };
    if (m === 'GET' && p === '/api/flows/search/filter' && queryOf(url).source === 'device') {
      const f = qy.filter ?? '';
      if (f.startsWith('tcp_flags'))
        return {
          status: 422,
          body: {
            error: {
              code: 'filter_invalid',
              message: "The field 'tcp_flags' cannot be searched here",
              details: [
                {
                  code: 'field_unavailable',
                  message: "The field 'tcp_flags' cannot be searched here",
                  start: 0,
                  end: 9,
                  field: 'tcp_flags',
                  expected: null,
                  suggestion: null,
                  candidates: null,
                  hint: null,
                  setting: null,
                },
              ],
            },
          },
        };
      return { status: 200, body: deviceInfo(f) };
    }
    if (m === 'GET' && p === '/api/flows/search/records/status' && queryOf(url).source === 'device')
      return {
        status: 200,
        body: {
          retention_h: 24,
          boundary: BOUNDARY,
          top_conversations: 500,
          rollup: 'table',
        },
      };
    if (m === 'GET' && p === '/api/flows/search/records' && queryOf(url).source === 'device')
      return {
        status: 200,
        body: {
          since: qy.since,
          until: qy.until,
          records_since: qy.since,
          clipped: false,
          retention_h: 24,
          top_conversations: 500,
          unsearched_bytes: 0,
          source: 'conversations',
          order: qy.order ?? 'desc',
          items: [row],
          next_cursor: null,
          has_more: false,
          filter: deviceInfo(qy.filter ?? ''),
        },
      };
    if (m === 'GET' && p === '/api/flows/search/suggest' && queryOf(url).source === 'device')
      return {
        status: 200,
        body: { field: qy.field, items: [], truncated: false, names: 'inventory' },
      };
    if (m === 'POST' && p === '/api/operations/estimate')
      return { status: 200, body: { rows: 1, direct: true, direct_max: 100_000 } };
    if (m === 'GET' && p.startsWith('/api/flows/')) {
      const filtered = !!qy.filter;
      return {
        status: 200,
        body: {
          since: qy.since ?? '',
          until: qy.until ?? '',
          source: filtered ? 'conversations' : 'minute',
          total_bytes: 700,
          other_bytes: 0,
          items: [
            {
              key: '10.0.0.1',
              label: '10.0.0.1',
              ip: '10.0.0.1',
              hostname: null,
              device_id: null,
              bytes: 700,
              packets: 7,
              flows: 2,
              share: 1,
            },
          ],
          bucket_s: 60,
          interface: null,
          series: [],
          ...(filtered
            ? {
                records_since: BOUNDARY,
                clipped: true,
                retention_h: 24,
                top_conversations: 500,
                unsearched_bytes: 4096,
                filter: deviceInfo(qy.filter!),
              }
            : {}),
        },
      };
    }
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
const input = () => screen.getByTestId('filter-input') as HTMLInputElement;
const withFilter = (calls: Call[], path: string, filter: string) =>
  calls.some((c) => pathOf(c.url) === path && queryOf(c.url).filter === filter);

describe('[1.10.0 search, on-prem] the Flows search bar in the device scope', () => {
  it('no q: the bar is added, every request is today’s (no filter, no search call)', async () => {
    const calls = setup();
    page();
    const bar = await screen.findByTestId('flow-search');
    expect(bar.getAttribute('data-scope')).toBe('device');
    expect(input().placeholder).toBe('Filter, e.g. exporter = core-sw AND port = 443');
    await within(await screen.findByTestId('chart-talkers')).findByText('10.0.0.1');
    // the existing controls stay (exporter select, side, range)
    expect(screen.getByLabelText('Exporter')).toBeInTheDocument();
    for (const path of [
      '/api/flows/top/talkers',
      '/api/flows/top/applications',
      '/api/flows/series',
    ]) {
      const c = calls.find((x) => pathOf(x.url) === path)!;
      expect(Object.keys(queryOf(c.url)).sort(), path).not.toContain('filter');
    }
    const tq = queryOf(calls.find((c) => pathOf(c.url) === '/api/flows/top/talkers')!.url);
    expect(Object.keys(tq).sort()).toEqual(['limit', 'side', 'since', 'until']);
    expect(Date.parse(tq.until!) - Date.parse(tq.since!)).toBe(3_600_000);
    expect(calls.some((c) => c.url.includes('/flows/device/filter'))).toBe(false);
    expect(calls.some((c) => c.url.includes('/flows/device/records?'))).toBe(false);
    expect(calls.some((c) => c.url.includes('/flows/cloud/'))).toBe(false);
    expect(screen.queryByTestId('device-records')).toBeNull();
    expect(screen.queryByTestId('device-search-notices')).toBeNull();
  });

  it('q in the URL: the views are asked with filter; rows table, notices and boundary appear', async () => {
    const calls = setup();
    page('/flows?q=port%20%3D%20443&range=24h');
    expect(await screen.findByText('port = 443', { selector: 'button' })).toBeInTheDocument();
    for (const path of [
      '/api/flows/top/talkers',
      '/api/flows/top/applications',
      '/api/flows/top/conversations',
      '/api/flows/series',
    ])
      await waitFor(() => expect(withFilter(calls, path, 'port = 443'), path).toBe(true));
    const rows = await screen.findByTestId('device-records');
    expect(screen.getByText('Conversations per minute')).toBeTruthy();
    expect((await within(rows).findByTestId('rec-src')).textContent).toBe('10.0.0.1 (pc-1)');
    expect(within(rows).getByTestId('rec-port').textContent).toBe('53 (dns)');
    expect(within(rows).getByTestId('rec-exporter').textContent).toBe('core-sw (10.0.0.254)');
    const rq = queryOf(
      calls.find(
        (c) => pathOf(c.url) === '/api/flows/search/records' && queryOf(c.url).source === 'device',
      )!.url,
    );
    expect(rq.filter).toBe('port = 443');
    expect(Date.parse(rq.until!) - Date.parse(rq.since!)).toBe(86_400_000);
    expect((await screen.findByTestId('device-search-basis')).textContent).toBe(
      'Filtered from the top conversations per minute (summaries)',
    );
    expect(screen.getByTestId('device-unsearched').textContent).toContain('“other”');
    expect(await screen.findByTestId('device-boundary')).toBeInTheDocument();
    expect(screen.getByTestId('flows-boundary')).toBeInTheDocument();
    // the limits panel of the on-prem summaries
    fireEvent.click(screen.getByTestId('limits-link'));
    const panel = screen.getByTestId('flow-limits');
    expect(panel.getAttribute('data-scope')).toBe('device');
    await waitFor(() =>
      expect(within(panel).getByText(/the top 500 conversations by bytes/)).toBeTruthy(),
    );
    expect(panel.textContent).toContain('the client’s port is not kept'.replace('’', "'"));
  });

  it('click adds a value, Alt-click excludes it; the URL carries the expression', async () => {
    setup();
    page();
    const talkers = await screen.findByTestId('chart-talkers');
    fireEvent.click(await within(talkers).findByText('10.0.0.1', { selector: 'button' }));
    await waitFor(() => expect(where).toContain('q=ip+%3D+10.0.0.1'));
    const rows = await screen.findByTestId('device-records');
    fireEvent.click(await within(rows).findByTestId('rec-out-if'), { altKey: true });
    await waitFor(() =>
      expect(new URLSearchParams(where.split('?')[1]).get('q')).toBe(
        'ip = 10.0.0.1 AND NOT out_if = 3',
      ),
    );
  });

  it('an unkept field is marked with the device wording; Add filter lists the device fields', async () => {
    const calls = setup();
    page();
    await screen.findByTestId('flow-search');
    fireEvent.change(input(), { target: { value: 'tcp_flags = syn' } });
    fireEvent.keyDown(input(), { key: 'Enter' });
    const err = await screen.findByTestId('filter-error');
    expect(within(err).getByTestId('filter-error-mark').textContent).toBe('tcp_flags');
    expect(err.textContent).toContain(
      'TCP flags cannot be searched for on-prem flows: the summaries do not keep it',
    );
    expect(where).not.toContain('q=');
    expect(calls.some((c) => c.url.includes('source=cloud'))).toBe(false);
    fireEvent.click(screen.getByTestId('filter-add'));
    const panel = await screen.findByTestId('filter-add-panel');
    expect(panel.textContent).toContain('Exporter');
    expect(panel.textContent).toContain('Input interface');
    expect(panel.textContent).toContain('the service port or a range a-b');
    expect(panel.textContent).not.toContain('Instance');
    expect(panel.textContent).not.toContain('Flow Logs source');
  });

  it('saved filters: the device list only; saving marks the scope and keeps the AWS entries', async () => {
    const cloudOne = { name: 'heartbeat', expr: 'port = 3343' };
    const deviceOne = { name: 'dns', expr: 'port = 53', scope: 'device' };
    const calls = setup({ flows_saved_filters: [cloudOne, deviceOne] });
    page('/flows?q=exporter%20%3D%20core-sw');
    await screen.findByText('exporter = core-sw', { selector: 'button' });
    fireEvent.click(screen.getByTestId('saved-open'));
    const dlg = await screen.findByTestId('saved-filters');
    const list = within(dlg).getByTestId('saved-list');
    expect(
      within(list)
        .getAllByRole('listitem')
        .map((x) => x.getAttribute('data-saved')),
    ).toEqual(['dns']);
    fireEvent.change(within(dlg).getByTestId('saved-name'), { target: { value: 'core' } });
    fireEvent.click(within(dlg).getByTestId('saved-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    const patch = calls.find((c) => c.method === 'PATCH')!;
    expect((patch.body as { preferences: Record<string, unknown> }).preferences).toEqual({
      flows_saved_filters: [
        cloudOne,
        deviceOne,
        { name: 'core', expr: 'exporter = core-sw', scope: 'device' },
      ],
    });
    // the saved filters are checked with the device grammar
    expect(
      calls.some((c) => c.url.includes('/flows/search/filter?source=device&filter=port+%3D+53')),
    ).toBe(true);
    expect(calls.some((c) => c.url.includes('source=cloud'))).toBe(false);
  });

  it('the toggle OFF (default): the device page is 1.9 — no bar, no clickable values, no /device/ request', async () => {
    const calls = setup({}, false);
    page('/flows?q=port%20%3D%20443&range=24h');
    const talkers = await screen.findByTestId('chart-talkers');
    await within(talkers).findByText('10.0.0.1');
    expect(screen.queryByTestId('flow-search')).toBeNull();
    expect(screen.queryByTestId('filter-input')).toBeNull();
    expect(screen.queryByTestId('limits-link')).toBeNull();
    expect(screen.queryByTestId('device-records')).toBeNull();
    // values are plain text, not buttons (no underline, nothing to click)
    expect(document.querySelector('[data-filter-value]')).toBeNull();
    expect(within(talkers).queryByText('10.0.0.1', { selector: 'button' })).toBeNull();
    // today's range control: the presets, no Custom, not in the URL (the URL's range is ignored)
    expect(screen.queryByTestId('cloud-range')).toBeNull();
    expect(screen.queryByText('Custom')).toBeNull();
    expect(screen.getByRole('tab', { name: '1 hour' }).getAttribute('aria-selected')).toBe('true');
    // no search request and no `filter` parameter, whatever the URL says; today's 1-hour range
    expect(calls.some((c) => c.url.includes('/flows/device/'))).toBe(false);
    expect(calls.some((c) => 'filter' in queryOf(c.url))).toBe(false);
    const tq = queryOf(calls.find((c) => pathOf(c.url) === '/api/flows/top/talkers')!.url);
    expect(Object.keys(tq).sort()).toEqual(['limit', 'side', 'since', 'until']);
    expect(Date.parse(tq.until!) - Date.parse(tq.since!)).toBe(3_600_000);
    // today's tab switch: the URL is replaced by `tab` alone
    fireEvent.click(screen.getByRole('tab', { name: 'Interfaces' }));
    await waitFor(() => expect(where).toBe('/flows?tab=interfaces'));
  });
});
