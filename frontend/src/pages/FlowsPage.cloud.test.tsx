import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '../i18n';
import { adminUser, Wrap } from '../test/v13';
import { mockAwsFetch, type Call } from '../test/aws';
import { cloudFlowRoutes, cloudStatus, pathOf, queryOf, VPC } from '../test/flowLogs';
import { FlowsPage } from './FlowsPage';

vi.mock('../components/flows/EChart', () => ({
  EChart: ({ testId }: { testId?: string }) => <div data-testid={testId} />,
}));

afterEach(() => vi.unstubAllGlobals());

function setup(
  features: { flows?: boolean; cloud_traffic?: boolean },
  prefs: Record<string, unknown> = {},
  status = cloudStatus,
): Call[] {
  return mockAwsFetch((m, url, body) => {
    const p = pathOf(url);
    if (m === 'GET' && p === '/api/setup/status')
      return { status: 200, body: { setup_required: false } };
    if (m === 'GET' && p === '/api/auth/me')
      return { status: 200, body: { user: { ...adminUser, preferences: prefs } } };
    if (m === 'PATCH' && p === '/api/auth/me/preferences')
      return {
        status: 200,
        body: {
          user: { ...adminUser, preferences: (body as { preferences: object }).preferences },
        },
      };
    if (m === 'GET' && p === '/api/settings/public')
      return { status: 200, body: { default_language: 'en', features } };
    if (m === 'GET' && p === '/api/flows/cloud/status') return { status: 200, body: status };
    const c = cloudFlowRoutes(m, url, body);
    if (c) return c;
    if (m === 'GET' && p === '/api/flows/exporters') return { status: 200, body: { items: [] } };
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

const page = () =>
  render(
    <Wrap auth>
      <FlowsPage />
    </Wrap>,
  );
const cloudCalls = (calls: Call[]) => calls.filter((c) => queryOf(c.url).scope === 'cloud');

describe('[1.10.0] Flows page: cloud scope', () => {
  it('cloud_traffic OFF: the page is as before (no switch, no cloud request)', async () => {
    const calls = setup({ flows: true });
    page();
    await screen.findByText('NetFlow · IPFIX · sFlow from 0 exporters');
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/flows/top'))).toBe(true));
    expect(screen.queryByTestId('flows-scope')).toBeNull();
    expect(screen.queryByTestId('flows-cloud')).toBeNull();
    expect(cloudCalls(calls)).toHaveLength(0);
    expect(calls.some((c) => c.url.includes('/flows/cloud/'))).toBe(false);
  });

  it('both OFF: the feature-off notice only', async () => {
    setup({});
    page();
    expect(await screen.findByTestId('feature-off')).toBeInTheDocument();
    expect(screen.queryByTestId('flows-scope')).toBeNull();
  });

  it('only cloud_traffic ON: cloud scope without the switch; filters, tops, breakdown', async () => {
    const calls = setup({ cloud_traffic: true });
    page();
    expect(await screen.findByTestId('flows-cloud')).toBeInTheDocument();
    expect(screen.queryByTestId('flows-scope')).toBeNull();
    // no device data is requested
    expect(calls.some((c) => c.url.startsWith('/api/flows/exporters'))).toBe(false);
    const talkers = await screen.findByTestId('chart-talkers');
    await within(talkers).findByText('10.0.1.10');
    const tq = queryOf(calls.find((c) => pathOf(c.url) === '/api/flows/top/talkers')!.url);
    expect(tq).toMatchObject({ scope: 'cloud', action: 'accept', group: 'ip', side: 'both' });
    // flow-only note (names: ids) and the degradation banner from /cloud/status
    expect(await screen.findByTestId('flow-only-note')).toBeInTheDocument();
    expect(screen.getByText(/Built from flow logs only/)).toBeInTheDocument();
    const deg = await screen.findByTestId('cloud-degraded');
    expect(deg.textContent).toContain(
      '12 objects older than the lookback were skipped (source central-logs).',
    );
    // [1.10.0 search] no filter: the requests are today's (no `filter` parameter)
    expect(calls.some((c) => 'filter' in queryOf(c.url))).toBe(false);
    // breakdown by VPC; clicking a row adds `vpc = <id>` to the search (the whole page)
    const row = await screen.findByText(VPC, { selector: 'button' });
    fireEvent.click(row.closest('tr')!);
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            pathOf(c.url) === '/api/flows/top/talkers' && queryOf(c.url).filter === `vpc = ${VPC}`,
        ),
      ).toBe(true),
    );
    expect(calls.some((c) => queryOf(c.url).vpc_id !== undefined)).toBe(false);
  });

  it('both ON: the switch (preference restored), Action and Group by saved in the account', async () => {
    const calls = setup(
      { flows: true, cloud_traffic: true },
      { flows_cloud: { scope: 'cloud', action: 'accept', group: 'ip', breakdown_by: 'vpc' } },
    );
    page();
    const sw = await screen.findByTestId('flows-scope');
    expect(within(sw).getByText('Devices (NetFlow / IPFIX / sFlow)')).toBeInTheDocument();
    expect(within(sw).getByText('AWS (VPC Flow Logs)').getAttribute('aria-selected')).toBe('true');
    await screen.findByTestId('flows-cloud');
    fireEvent.click(within(screen.getByTestId('cloud-action')).getByText('Rejected'));
    fireEvent.change(screen.getByTestId('cloud-group'), { target: { value: 'cidr' } });
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            pathOf(c.url) === '/api/flows/top/talkers' &&
            queryOf(c.url).action === 'reject' &&
            queryOf(c.url).group === 'cidr',
        ),
      ).toBe(true),
    );
    await waitFor(
      () =>
        expect(
          calls.filter((c) => c.method === 'PATCH' && c.url === '/api/auth/me/preferences').at(-1)
            ?.body,
        ).toEqual({
          preferences: {
            // a merge patch: only the changed fields
            flows_cloud: { action: 'reject', group: 'cidr' },
          },
        }),
      { timeout: 2000 },
    );
    // back to devices: the device views, no cloud filters
    fireEvent.click(within(sw).getByText('Devices (NetFlow / IPFIX / sFlow)'));
    await waitFor(() => expect(screen.queryByTestId('flows-cloud')).toBeNull());
    expect(await screen.findByText('Exporters')).toBeInTheDocument();
  });

  it('the banner: a source health reason reads in words (no raw limit: code); the status range covers the anchored minute', async () => {
    const calls = setup(
      { cloud_traffic: true },
      {},
      {
        ...cloudStatus,
        degraded: [
          {
            source_id: 1,
            source_name: 'central-logs',
            code: 'too_large',
            count: 1,
            since: '2026-12-09T02:00:00Z',
            setting: 'cloud_traffic_max_object_mb',
          },
          {
            source_id: 1,
            source_name: 'central-logs',
            code: 'limit:cloud_traffic_max_object_mb',
            count: null,
            since: null,
            setting: 'cloud_traffic_max_object_mb',
          },
        ],
      },
    );
    page();
    const deg = await screen.findByTestId('cloud-degraded');
    const limit = deg.querySelector('[data-code="limit:cloud_traffic_max_object_mb"]')!;
    expect(limit.textContent).toContain('Source central-logs:');
    expect(limit.textContent).not.toContain('limit:cloud_traffic_max_object_mb');
    expect(deg.querySelector('[data-code="too_large"]')!.textContent).toContain('central-logs');
    // the banner's counters are per hour: its query ends one minute after the page's anchored range
    const st = calls.find((c) => pathOf(c.url) === '/api/flows/cloud/status')!;
    const tq = calls.find((c) => pathOf(c.url) === '/api/flows/top/talkers')!;
    expect(Date.parse(queryOf(st.url).until!) - Date.parse(queryOf(tq.url).until!)).toBe(60_000);
  });

  it('ENI interface traffic and the names-partial hint', async () => {
    const calls = setup(
      { cloud_traffic: true },
      {},
      { ...cloudStatus, names: 'partial', degraded: [] },
    );
    page();
    await screen.findByTestId('flows-cloud');
    expect(await screen.findByTestId('names-partial')).toBeInTheDocument();
    expect(screen.queryByTestId('cloud-degraded')).toBeNull();
    fireEvent.click(screen.getByRole('tab', { name: 'Interfaces' }));
    expect(await screen.findByText('Choose an ENI')).toBeInTheDocument();
    // [1.10.0 search] the cascading selects stay on the Interfaces tab only (mounted with it)
    const eniSel = screen.getByTestId('cloud-filter-eni');
    await within(eniSel).findByRole('option', { name: 'eni-0aaaaaaaaaaaaaaaa' });
    fireEvent.change(eniSel, { target: { value: 'eni-0aaaaaaaaaaaaaaaa' } });
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            pathOf(c.url) === '/api/flows/series' &&
            queryOf(c.url).eni_id === 'eni-0aaaaaaaaaaaaaaaa',
        ),
      ).toBe(true),
    );
  });
});
