// [1.10.0 search, exposure] The "Internet exposure" tab of Flows › AWS (architecture § 15.2.36):
// absent (and never asked for) while `flows_exposure_enabled` is OFF; ON: the rows in the answer's
// order with the sensitive mark (glyph + word), the target, port / protocol, sources, the ACCEPT /
// REJECT split, the top sources with "and K more", the empty states, "Open in search" (q = the
// row's search_q, the same range, the Top tab) and "Save filter" — against the api.md shapes with a
// mocked fetch.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useEffect } from 'react';
import { useLocation } from 'react-router';
import i18n from '../i18n';
import { adminUser, Wrap } from '../test/v13';
import { mockAwsFetch, type Call } from '../test/aws';
import { cloudFlowRoutes, cloudStatus, ENI_A, pathOf, queryOf, VPC } from '../test/flowLogs';
import type { Exposure, ExposureItem } from '../api/types';
import { parsePortList } from '../lib/flowLogs';
import { FlowsPage } from './FlowsPage';

vi.mock('../components/flows/EChart', () => ({
  EChart: ({ testId }: { testId?: string }) => <div data-testid={testId} />,
}));

afterEach(() => {
  vi.unstubAllGlobals();
  void i18n.changeLanguage('en');
});

let where = '';
function Probe() {
  const l = useLocation();
  useEffect(() => {
    where = `${l.pathname}${l.search}`;
  });
  return null;
}

const BASE =
  'direction = in AND NOT src_ip IN (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, ' +
  'fc00::/7, 169.254.0.0/16, 127.0.0.0/8, 224.0.0.0/4, 0.0.0.0, fe80::/10, ::1, ff00::/8, ::)';
const rdpQ = `eni = ${ENI_A} AND protocol = tcp AND dst_port = 3389 AND ${BASE}`;

function item(extra: Partial<ExposureItem> = {}): ExposureItem {
  return {
    target: {
      eni: ENI_A,
      instance_id: 'i-0123456789abcdef0',
      name: 'rdp-host',
      subnet_id: 'subnet-0123456789abcdef0',
      vpc_id: VPC,
    },
    protocol: 6,
    protocol_name: 'tcp',
    port: 3389,
    sensitive: true,
    public_sources: 3,
    records: 30,
    packets: 60,
    bytes: 3600,
    accept: { packets: 30, bytes: 1800 },
    reject: { packets: 30, bytes: 1800 },
    first_seen: '2026-12-11T09:50:00Z',
    last_seen: '2026-12-11T09:59:59Z',
    top_sources: [
      { ip: '192.0.2.30', packets: 20, bytes: 1200, action_mix: 'mixed' },
      { ip: '198.51.100.20', packets: 20, bytes: 1200, action_mix: 'reject' },
    ],
    more_sources: 1,
    search_q: rdpQ,
    search_q_reason: null,
    ...extra,
  };
}

function exposure(extra: Partial<Exposure> = {}): Exposure {
  return {
    since: '2026-12-11T09:00:00Z',
    until: '2026-12-11T10:00:00Z',
    records_since: '2026-12-11T09:00:00Z',
    clipped: false,
    retention_h: 72,
    sources: [
      {
        id: 1,
        name: 'central-logs',
        raw_store: true,
        records_from: '2026-12-10T00:00:00Z',
        deleted: false,
      },
    ],
    action: 'all',
    reason: null,
    items: [
      item(),
      item({
        port: 443,
        sensitive: false,
        public_sources: 4,
        search_q: rdpQ.replace('3389', '443'),
        more_sources: 0,
        top_sources: [{ ip: '203.0.113.40', packets: 20, bytes: 1200, action_mix: 'accept' }],
      }),
    ],
    truncated: false,
    row_cap: 1000,
    row_cap_setting: 'cloud_traffic_search_page_max',
    top_sources_n: 2,
    sensitive_ports: [22, 3389],
    filter: {
      expr: '',
      normalized: '',
      empty: true,
      conjuncts: [],
      coarse: {},
      rr: { eligible: false, kind: null, port: null, protocol: null, reason: 'not_narrow' },
      warnings: [],
      resolved: [],
    },
    names: 'inventory',
    untrusted_fields: ['items.target.name'],
    degraded: [],
    ...extra,
  };
}

function setup(opts: { on?: boolean; answer?: Exposure; lang?: 'en' | 'he' } = {}): Call[] {
  const on = opts.on ?? true;
  return mockAwsFetch((m, url, body) => {
    const p = pathOf(url);
    if (m === 'GET' && p === '/api/setup/status')
      return { status: 200, body: { setup_required: false } };
    if (m === 'GET' && p === '/api/auth/me')
      return {
        status: 200,
        body: { user: { ...adminUser, language: opts.lang ?? 'en', preferences: {} } },
      };
    if (m === 'PATCH' && p === '/api/auth/me/preferences')
      return {
        status: 200,
        body: {
          user: { ...adminUser, preferences: (body as { preferences: object }).preferences },
        },
      };
    if (m === 'GET' && p === '/api/settings/public')
      return {
        status: 200,
        body: {
          default_language: 'en',
          features: { cloud_traffic: true },
          ...(on ? { flows_exposure: true } : {}),
        },
      };
    if (m === 'GET' && p === '/api/flows/cloud/status') return { status: 200, body: cloudStatus };
    if (m === 'GET' && p === '/api/flows/cloud/exposure')
      return { status: 200, body: opts.answer ?? exposure() };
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

const page = (url = '/flows?scope=cloud') =>
  render(
    <Wrap auth initialEntries={[url]}>
      <FlowsPage />
      <Probe />
    </Wrap>,
  );

const exposureCalls = (calls: Call[]) =>
  calls.filter((c) => pathOf(c.url).startsWith('/api/flows/cloud/exposure'));

describe('[1.10.0 search, exposure] the Internet exposure tab', () => {
  it('OFF: no tab, and no /exposure request (even with tab=exposure in the URL)', async () => {
    const calls = setup({ on: false });
    page('/flows?scope=cloud&tab=exposure');
    await screen.findByTestId('flows-cloud');
    await screen.findByRole('tab', { name: 'Top lists' });
    expect(screen.queryByRole('tab', { name: 'Internet exposure' })).toBeNull();
    expect(screen.queryByTestId('flow-exposure')).toBeNull();
    await new Promise((r) => setTimeout(r, 50));
    expect(exposureCalls(calls)).toEqual([]);
    expect(screen.getByTestId('flow-search')).toBeInTheDocument(); // the Top tab
  });

  it('ON: the tab lists the rows, sensitive first with glyph + word, with the page range', async () => {
    const calls = setup();
    page('/flows?scope=cloud&range=6h');
    fireEvent.click(await screen.findByRole('tab', { name: 'Internet exposure' }));
    const rows = await screen.findAllByTestId('exposure-row');
    expect(where).toContain('tab=exposure');
    const q = queryOf(exposureCalls(calls)[0].url);
    expect(q.action).toBe('all');
    expect(Date.parse(q.until!) - Date.parse(q.since!)).toBe(6 * 3_600_000);
    expect(rows.map((r) => r.getAttribute('data-port'))).toEqual(['3389', '443']);
    expect(rows[0].getAttribute('data-sensitive')).toBe('true');
    const tag = within(rows[0]).getByTestId('exposure-sensitive');
    expect(tag.textContent).toBe('Sensitive');
    expect(tag.querySelector('svg')).not.toBeNull(); // a glyph, not colour alone
    expect(within(rows[1]).queryByTestId('exposure-sensitive')).toBeNull();
    expect(within(rows[0]).getByTestId('exposure-target').textContent).toBe(`rdp-host ${ENI_A}`);
    expect(within(rows[0]).getByTestId('exposure-port').textContent).toBe('3389/tcp');
    expect(within(rows[0]).getByTestId('exposure-sources').textContent).toBe('3');
    expect(within(rows[0]).getByTestId('exposure-accept').textContent).toContain('30 packets');
    expect(within(rows[0]).getByTestId('exposure-reject').textContent).toContain('30 packets');
    expect(screen.getByTestId('exposure-limits').textContent).toBe(
      'Cloud side only; a flow log shows connection attempts, not whether a service was exploited; names need the inventory. Records AWS delivered late are counted too: they are real connection attempts.',
    );
    // the range control stays (the page's range)
    expect(screen.getByTestId('cloud-range')).toBeInTheDocument();
    // top sources with "and K more"
    fireEvent.click(within(rows[0]).getByTestId('exposure-expand'));
    const tops = within(rows[0]).getAllByTestId('exposure-top-source');
    expect(tops.map((x) => x.getAttribute('data-ip'))).toEqual(['192.0.2.30', '198.51.100.20']);
    expect(tops[0].textContent).toContain('ACCEPT and REJECT');
    expect(within(rows[0]).getByTestId('exposure-more').textContent).toBe('and 1 more');
    // the action choice asks again
    fireEvent.click(
      within(screen.getByTestId('exposure-action')).getByRole('tab', { name: /reject/i }),
    );
    await waitFor(() =>
      expect(exposureCalls(calls).some((c) => queryOf(c.url).action === 'reject')).toBe(true),
    );
  });

  it('Open in search: q = the row filter, the same range, the Top tab', async () => {
    setup();
    page('/flows?scope=cloud&tab=exposure');
    const rows = await screen.findAllByTestId('exposure-row');
    fireEvent.click(within(rows[0]).getByTestId('exposure-open'));
    await waitFor(() => expect(where).not.toContain('tab=exposure'));
    const u = new URLSearchParams(where.split('?')[1]);
    expect(u.get('q')).toBe(rdpQ);
    expect(u.get('range')).toBe('custom');
    expect(u.get('since')).toBe('2026-12-11T09:00:00Z');
    expect(u.get('until')).toBe('2026-12-11T10:00:00Z');
    expect(u.get('action')).toBe('all');
    expect(await screen.findByTestId('flow-search')).toBeInTheDocument();
  });

  it('Save filter: the saved-filters dialog with the row filter (cloud scope)', async () => {
    const calls = setup();
    page('/flows?scope=cloud&tab=exposure');
    const rows = await screen.findAllByTestId('exposure-row');
    fireEvent.click(within(rows[0]).getByTestId('exposure-save'));
    const dlg = await screen.findByTestId('saved-filters');
    fireEvent.change(within(dlg).getByTestId('saved-name'), { target: { value: 'RDP exposed' } });
    fireEvent.click(within(dlg).getByTestId('saved-save'));
    await waitFor(
      () =>
        expect(calls.filter((c) => c.method === 'PATCH').at(-1)?.body).toEqual({
          preferences: { flows_saved_filters: [{ name: 'RDP exposed', expr: rdpQ }] },
        }),
      { timeout: 2000 },
    );
  });

  it('empty states: no stored records (how to turn the store on); nothing public', async () => {
    setup({ answer: exposure({ reason: 'no_records_stored', items: [], sources: [] }) });
    const { unmount } = page('/flows?scope=cloud&tab=exposure');
    const e = await screen.findByTestId('exposure-empty');
    expect(e.getAttribute('data-reason')).toBe('no_records_stored');
    expect(e.textContent).toContain('Store records for search');
    expect(within(e).getByRole('link').getAttribute('href')).toBe('/settings?tab=cloud');
    unmount();
    setup({ answer: exposure({ items: [], clipped: true }) });
    page('/flows?scope=cloud&tab=exposure');
    const n = await screen.findByTestId('exposure-empty');
    expect(n.getAttribute('data-reason')).toBe('none_public');
    expect(screen.getByTestId('exposure-clipped')).toBeInTheDocument();
  });

  it('a truncated answer says so; a row without search_q cannot be opened', async () => {
    setup({
      answer: exposure({
        truncated: true,
        items: [item({ search_q: null, search_q_reason: 'too_long' })],
      }),
    });
    page('/flows?scope=cloud&tab=exposure');
    expect((await screen.findByTestId('exposure-truncated')).textContent).toContain(
      'cloud_traffic_search_page_max',
    );
    const open = screen.getByTestId('exposure-open') as HTMLButtonElement;
    expect(open.disabled).toBe(true);
    expect(open.title).toContain('too_long');
  });

  it('Hebrew: the tab and the texts', async () => {
    setup({ lang: 'he' });
    page('/flows?scope=cloud&tab=exposure');
    const rows = await screen.findAllByTestId('exposure-row');
    expect(screen.getByRole('tab', { name: 'חשיפה לאינטרנט' })).toBeInTheDocument();
    expect(within(rows[0]).getByTestId('exposure-sensitive').textContent).toBe('רגיש');
    expect(screen.getByTestId('exposure-limits').textContent).toContain(
      'גם רשומות ש-AWS מסר באיחור נספרות: אלה ניסיונות התחברות אמיתיים.',
    );
    expect(
      within(rows[0]).getByTestId('exposure-port').querySelector('bdi')?.getAttribute('dir'),
    ).toBe('ltr');
  });
});

describe('[exposure] the sensitive ports field', () => {
  it('parses a list of ports, refuses bad ones', () => {
    expect(parsePortList('22, 3389 445')).toEqual([22, 3389, 445]);
    expect(parsePortList('')).toEqual([]);
    expect(parsePortList('0')).toBeNull();
    expect(parsePortList('65536')).toBeNull();
    expect(parsePortList('22, 22')).toBeNull();
    expect(parsePortList('ssh')).toBeNull();
  });
});

describe('[1.11 exposure rollup] blocked scans merged into one row', () => {
  const rollQ =
    `eni = ${ENI_A} AND protocol = tcp AND dst_port = 1000-1099 AND NOT dst_port IN (1050) ` +
    `AND ${BASE}`;
  const rolled = () =>
    exposure({
      reject_rollup: {
        min_ports: 10,
        setting: 'cloud_traffic_exposure_reject_rollup',
        min_ports_setting: 'cloud_traffic_exposure_rollup_min_ports',
      },
      items: [
        item({ rollup: null }),
        item({
          port: 1000,
          sensitive: false,
          public_sources: 2,
          records: 109,
          packets: 109,
          bytes: 4360,
          accept: { packets: 0, bytes: 0 },
          reject: { packets: 109, bytes: 4360 },
          top_sources: [{ ip: '203.0.113.99', packets: 99, bytes: 3960, action_mix: 'reject' }],
          more_sources: 1,
          search_q: rollQ,
          rollup: { port_from: 1000, port_to: 1099, ports: 99 },
        }),
      ],
    });

  it('OFF (no rollup in the answer): every row is per port, no rollup legend', async () => {
    setup();
    page('/flows?scope=cloud&tab=exposure');
    const rows = await screen.findAllByTestId('exposure-row');
    expect(rows.map((r) => r.getAttribute('data-rollup'))).toEqual([null, null]);
    expect(screen.queryByTestId('exposure-rollup')).toBeNull();
    expect(screen.queryByTestId('exposure-legend-rollup')).toBeNull();
  });

  it('ON: the merged row shows the range, the port count, its tag and (i)', async () => {
    setup({ answer: rolled() });
    page('/flows?scope=cloud&tab=exposure');
    const rows = await screen.findAllByTestId('exposure-row');
    expect(rows.map((r) => r.getAttribute('data-rollup'))).toEqual([null, '99']);
    expect(within(rows[0]).getByTestId('exposure-port').textContent).toBe('3389/tcp');
    const roll = within(rows[1]).getByTestId('exposure-rollup');
    expect(within(roll).getByTestId('exposure-port').textContent).toBe('1000–1099/tcp (99 ports)');
    expect(roll.textContent).toContain('Blocked scan');
    expect(within(roll).getByRole('button', { name: /Blocked scan/ })).toBeInTheDocument();
    expect(within(rows[1]).getByTestId('exposure-reject').textContent).toContain('109 packets');
    expect(screen.getByTestId('exposure-legend-rollup').textContent).toContain(
      'Blocked scans merged (from 10 rejected-only ports)',
    );
    // Open in search: the rollup's own exact filter
    fireEvent.click(within(rows[1]).getByTestId('exposure-open'));
    await waitFor(() => expect(where).not.toContain('tab=exposure'));
    expect(new URLSearchParams(where.split('?')[1]).get('q')).toBe(rollQ);
  });

  it('Hebrew: the merged row reads RTL, the range stays LTR', async () => {
    setup({ answer: rolled(), lang: 'he' });
    page('/flows?scope=cloud&tab=exposure');
    const rows = await screen.findAllByTestId('exposure-row');
    const port = within(rows[1]).getByTestId('exposure-port');
    expect(port.textContent).toBe('1000–1099/tcp (99 פורטים)');
    expect(port.querySelector('bdi')?.getAttribute('dir')).toBe('ltr');
    expect(within(rows[1]).getByTestId('exposure-rollup').textContent).toContain('סריקה חסומה');
  });
});
