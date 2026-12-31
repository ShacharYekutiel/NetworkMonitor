import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '../../i18n';
import type { Settings } from '../../api/types';
import { Wrap } from '../../test/v13';
import { mkConn, mockAwsFetch, type Route } from '../../test/aws';
import {
  cwlSource,
  discovered,
  failedListTest,
  mkRaw,
  mkSource,
  okTest,
  recordsStatus,
} from '../../test/flowLogs';
import { CloudTab as AwsTab } from '../cloud/CloudTab';
import { FlowLogSourcesCard } from './FlowLogSourcesCard';
import { expectEveryFieldHasHelp, HelpOn } from '../../test/help';

afterEach(() => vi.unstubAllGlobals());

const settings = (extra: Record<string, unknown> = {}) =>
  ({
    feature_cloud_traffic_enabled: true,
    cloud_traffic_require_test: true,
    cloud_traffic_poll_s: 300,
    cloud_traffic_cidr_blocks: [],
    ...extra,
  }) as unknown as Settings;

const conns = [mkConn(1, 'Default', { is_default: true, region: 'eu-west-1' })];

function routes(extra: Route = () => undefined): Route {
  return (m, url, body) => {
    const r = extra(m, url, body);
    if (r) return r;
    if (m === 'GET' && url === '/api/cloud/connections') return { status: 200, body: conns };
    if (m === 'GET' && url === '/api/cloud/traffic/sources')
      return { status: 200, body: { items: [mkSource(1), cwlSource] } };
    return undefined;
  };
}

async function row(name: string): Promise<HTMLElement> {
  let r: HTMLElement | null = null;
  await waitFor(() => {
    r = document.querySelector<HTMLElement>(`tr[data-source="${name}"]`);
    expect(r).toBeTruthy();
  });
  return r!;
}

describe('[1.10.0] Settings → AWS → VPC Flow Logs', () => {
  it('OFF: the card is absent and nothing of flow logs is requested', async () => {
    const calls = mockAwsFetch(routes());
    render(
      <Wrap>
        <AwsTab settings={settings({ feature_cloud_traffic_enabled: false })} />
      </Wrap>,
    );
    await screen.findByText('Shared AWS connections', { exact: false }).catch(() => null);
    await waitFor(() => expect(calls.some((c) => c.url === '/api/cloud/connections')).toBe(true));
    expect(screen.queryByTestId('flowlog-sources-card')).toBeNull();
    expect(calls.some((c) => c.url.includes('flowlogs'))).toBe(false);
  });

  it('ON: lists the sources with destination, location, hop badge, health and lag', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap>
        <AwsTab settings={settings()} />
      </Wrap>,
    );
    expect(await screen.findByText('VPC Flow Logs')).toBeInTheDocument();
    const r = await row('central-logs');
    expect(r.textContent).toContain('example-flow-logs/central/');
    expect(r.textContent).toContain('S3');
    expect(within(r).getByTestId('hop-badge')).toBeInTheDocument();
    expect(r.querySelector('[data-health="ok"]')?.textContent).toContain('OK');
    expect(r.textContent).toContain('7 min');
    expect(r.textContent).toContain('4.2k');
    const c = await row('prod-cwl');
    expect(c.textContent).toContain('/aws/vpc/flowlogs');
    expect(c.querySelector('[data-health="disabled"]')?.textContent).toContain('Disabled');
    expect(within(c).getByTestId('flowlog-poll')).toBeDisabled();
    expect(screen.getByTestId('flowlog-add').textContent).toContain('Add source');
    expect(screen.getByTestId('flowlog-discover-open').textContent).toBe('Discover flow logs');
  });

  it('Enable runs a Test first and sends its test_id', async () => {
    const calls = mockAwsFetch(
      routes((m, url) => {
        if (m === 'POST' && url === '/api/cloud/test') return { status: 200, body: okTest };
        if (m === 'PATCH' && url === '/api/cloud/traffic/sources/2')
          return { status: 200, body: { ...cwlSource, enabled: true } };
        return undefined;
      }),
    );
    render(
      <Wrap>
        <FlowLogSourcesCard settings={settings()} />
      </Wrap>,
    );
    fireEvent.click(within(await row('prod-cwl')).getByTestId('flowlog-enable'));
    fireEvent.click(await screen.findByTestId('flowlog-run-confirm'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.find((c) => c.url === '/api/cloud/test')?.body).toEqual({
      target: 'traffic_source',
      source_id: 2,
      source: null,
    });
    expect(calls.find((c) => c.method === 'PATCH')?.body).toEqual({
      enabled: true,
      test_id: 't_5f0c',
    });
  });

  it('Enable with a failing Test shows the step and its hint with the values; no PATCH', async () => {
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/test'
          ? { status: 200, body: failedListTest }
          : undefined,
      ),
    );
    render(
      <Wrap>
        <FlowLogSourcesCard settings={settings()} />
      </Wrap>,
    );
    fireEvent.click(within(await row('prod-cwl')).getByTestId('flowlog-enable'));
    fireEvent.click(await screen.findByTestId('flowlog-run-confirm'));
    const hint = await screen.findByText(
      (_, el) => el?.getAttribute('data-hint') === 's3_list_permission',
    );
    expect(hint.textContent).toContain('s3:ListBucket');
    expect(hint.querySelector('[data-value="bucket"]')?.textContent).toBe('example-flow-logs');
    expect(document.querySelector('[data-step="list"]')?.getAttribute('data-ok')).toBe('false');
    expect(calls.some((c) => c.method === 'PATCH')).toBe(false);
  });

  it('Poll now and Disable', async () => {
    const calls = mockAwsFetch(
      routes((m, url) => {
        if (m === 'POST' && url === '/api/cloud/traffic/sources/1/poll')
          return { status: 202, body: { queued: true } };
        if (m === 'PATCH' && url === '/api/cloud/traffic/sources/1')
          return { status: 200, body: mkSource(1, { enabled: false }) };
        return undefined;
      }),
    );
    render(
      <Wrap>
        <FlowLogSourcesCard settings={settings()} />
      </Wrap>,
    );
    const r = await row('central-logs');
    fireEvent.click(within(r).getByTestId('flowlog-poll'));
    fireEvent.click(within(r).getByTestId('flowlog-disable'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.some((c) => c.url === '/api/cloud/traffic/sources/1/poll')).toBe(true);
    expect(calls.find((c) => c.method === 'PATCH')?.body).toEqual({ enabled: false });
  });

  it('Discover: the shared access block never names Bedrock (en / he)', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap>
        <FlowLogSourcesCard settings={settings()} />
      </Wrap>,
    );
    fireEvent.click(await screen.findByTestId('flowlog-discover-open'));
    const access = await screen.findByTestId('aws-access');
    expect(access.textContent).toContain('How to reach AWS');
    expect(access.textContent).not.toMatch(/bedrock/i);
    expect(document.body.textContent).not.toMatch(/bedrock/i);
  });

  it('Discover: unsupported rows greyed with the reason; Use opens the form prefilled', async () => {
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/traffic/discover'
          ? { status: 200, body: discovered }
          : undefined,
      ),
    );
    render(
      <Wrap>
        <FlowLogSourcesCard settings={settings()} />
      </Wrap>,
    );
    fireEvent.click(await screen.findByTestId('flowlog-discover-open'));
    const run = await screen.findByTestId('discover-run');
    await waitFor(() => expect(run).not.toBeDisabled());
    fireEvent.click(run);
    await screen.findAllByTestId('discover-use');
    expect(calls.find((c) => c.url === '/api/cloud/traffic/discover')?.body).toEqual({
      connection_id: null,
      access: null,
      region: 'eu-west-1',
      destination: null,
    });
    const parquet = document.querySelector('tr[data-flow-log="fl-0fedcba9876543210"]')!;
    expect(parquet.getAttribute('data-supported')).toBe('false');
    expect(parquet.textContent).toContain('Parquet files are not supported');
    // 1.10 owner retest: the destination column keeps a minimum width (never two letters per
    // line), breaks at separators before anywhere, and carries the full value in the title
    const destTh = within(screen.getByTestId('flowlog-discover'))
      .getAllByRole('columnheader')
      .find((h) => h.textContent === 'Destination')!;
    expect(destTh.className).toContain('min-w-[13rem]');
    expect(destTh.className).toContain('max-w-[18rem]');
    const destCells = screen.getAllByTestId('discover-destination');
    for (const c of destCells) {
      expect(c.className).toContain('min-w-[13rem]');
      expect(c.className).toContain('max-w-[18rem]');
      const v = c.querySelector('bdi')!;
      expect(v.className).not.toContain('break-all');
      expect(v.className).toContain('[overflow-wrap:anywhere]');
      expect(v.getAttribute('title')).toBe(v.textContent);
    }
    const s3 = document.querySelector(
      'tr[data-flow-log="fl-0123456789abcdef0"] [data-testid="discover-destination"] bdi',
    )!;
    expect(s3.textContent).toBe('example-flow-logs/central/');
    expect(s3.querySelectorAll('wbr').length).toBe(1);
    // NET-255: the wide dialog, and the action column pinned at the inline-end edge (never
    // pushed out of view by the destination column)
    expect(screen.getByTestId('flowlog-discover').className).toContain('max-w-[1080px]');
    for (const a of screen.getAllByTestId('discover-action')) {
      expect(a.className).toContain('sticky');
      expect(a.className).toContain('end-0');
      expect(a.className).toContain('whitespace-nowrap');
    }
    fireEvent.click(screen.getByTestId('discover-use'));
    const form = await screen.findByTestId('flowlog-source-form');
    expect((within(form).getByTestId('flowlog-bucket') as HTMLInputElement).value).toBe(
      'example-flow-logs',
    );
    expect((within(form).getByTestId('flowlog-prefix') as HTMLInputElement).value).toBe('central/');
    expect((within(form).getByTestId('flowlog-ids') as HTMLInputElement).value).toBe(
      'fl-0123456789abcdef0',
    );
    expect((within(form).getByTestId('flowlog-layout') as HTMLSelectElement).value).toBe('hive');
  });

  it('Discover denied: the optional policy line', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/traffic/discover'
          ? {
              status: 200,
              body: {
                items: [],
                truncated: false,
                error: { code: 'aws_ec2_access_denied', message: 'x' },
              },
            }
          : undefined,
      ),
    );
    render(
      <Wrap>
        <FlowLogSourcesCard settings={settings()} />
      </Wrap>,
    );
    fireEvent.click(await screen.findByTestId('flowlog-discover-open'));
    const run = await screen.findByTestId('discover-run');
    await waitFor(() => expect(run).not.toBeDisabled());
    fireEvent.click(run);
    expect((await screen.findByTestId('discover-denied')).textContent).toContain(
      'ec2:DescribeFlowLogs',
    );
  });

  it('Limits: every limit with its range and reason; saves the changed keys', async () => {
    const calls = mockAwsFetch(
      routes((m, url, body) =>
        m === 'PUT' && url === '/api/settings'
          ? { status: 200, body: { ...settings(), ...(body as object) } }
          : undefined,
      ),
    );
    render(
      <Wrap>
        <FlowLogSourcesCard settings={settings()} />
      </Wrap>,
    );
    const limits = await screen.findByTestId('flowlog-limits');
    expect(limits.textContent).toContain('Range 60–3,600 · default 300');
    expect(limits.textContent).toContain('AWS delivers S3 objects every 1–10 minutes');
    fireEvent.change(within(limits).getByTestId('limit-cloud_traffic_poll_s'), {
      target: { value: '600' },
    });
    fireEvent.click(within(limits).getByTestId('cidr-add'));
    const row0 = limits.querySelector('[data-cidr-row="0"]')!;
    const [name, cidr] = row0.querySelectorAll('input');
    fireEvent.change(name, { target: { value: 'Office' } });
    fireEvent.change(cidr, { target: { value: '10.20.0.0/16' } });
    fireEvent.submit(limits);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({
      cloud_traffic_poll_s: 600,
      cloud_traffic_cidr_blocks: [{ name: 'Office', cidr: '10.20.0.0/16' }],
    });
  });
});

describe('[1.11 exposure rollup] the blocked-scan rollup settings', () => {
  it('OFF by default; the toggle and the minimum ports are saved as changed', async () => {
    const calls = mockAwsFetch(
      routes((m, url, body) =>
        m === 'PUT' && url === '/api/settings'
          ? { status: 200, body: { ...settings(), ...(body as object) } }
          : undefined,
      ),
    );
    render(
      <Wrap>
        <FlowLogSourcesCard settings={settings()} />
      </Wrap>,
    );
    const limits = await screen.findByTestId('flowlog-limits');
    const box = within(screen.getByTestId('exposure-rollup')).getByRole('checkbox');
    expect((box as HTMLInputElement).checked).toBe(false);
    const min = within(limits).getByTestId(
      'limit-cloud_traffic_exposure_rollup_min_ports',
    ) as HTMLInputElement;
    expect(min.value).toBe('10');
    expect(limits.textContent).toContain('Range 2–65,535 · default 10');
    expect(limits.textContent).toContain('Merge blocked scans into one row per ENI');
    fireEvent.click(box);
    fireEvent.change(min, { target: { value: '25' } });
    fireEvent.submit(limits);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({
      cloud_traffic_exposure_rollup_min_ports: 25,
      cloud_traffic_exposure_reject_rollup: true,
    });
  });

  it('a stored ON value shows checked; a minimum of 1 is refused', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap>
        <FlowLogSourcesCard
          settings={settings({
            cloud_traffic_exposure_reject_rollup: true,
            cloud_traffic_exposure_rollup_min_ports: 40,
          })}
        />
      </Wrap>,
    );
    const limits = await screen.findByTestId('flowlog-limits');
    const box = within(screen.getByTestId('exposure-rollup')).getByRole('checkbox');
    expect((box as HTMLInputElement).checked).toBe(true);
    const min = within(limits).getByTestId(
      'limit-cloud_traffic_exposure_rollup_min_ports',
    ) as HTMLInputElement;
    expect(min.value).toBe('40');
    fireEvent.change(min, { target: { value: '1' } });
    expect(min.getAttribute('aria-invalid')).toBe('true');
  });
});

describe('[help] VPC Flow Logs card: limits and Discover have their (i) help', () => {
  it('the limits (with a CIDR block row) and the Discover dialog', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap>
        <HelpOn>
          <FlowLogSourcesCard settings={settings()} />
        </HelpOn>
      </Wrap>,
    );
    const limits = await screen.findByTestId('flowlog-limits');
    fireEvent.click(within(limits).getByTestId('cidr-add'));
    // require test + 23 limits + 6 record store + 15 search limits ([1.10.0] + filter errors,
    // candidates, suggestions) + the two inputs of a CIDR row
    // + [exposure] the toggle, the sensitive ports and the top-sources number
    // + [1.11 exposure rollup] its toggle and its minimum ports
    expect(expectEveryFieldHasHelp(limits)).toEqual({ fields: 52, covered: 52 });
    fireEvent.click(await screen.findByTestId('flowlog-discover-open'));
    const run = await screen.findByTestId('discover-run');
    const dialog = run.closest('[role="dialog"]') as HTMLElement;
    const r = expectEveryFieldHasHelp(dialog);
    expect(r.covered).toBe(r.fields);
  });
});

describe('[1.10.0 search] A: the record store on the sources card', () => {
  const stored = mkSource(1, { raw_store: true, raw: mkRaw() });
  const over = mkSource(3, {
    name: 'busy-logs',
    raw_store: true,
    health: 'warning',
    health_reasons: ['limit:cloud_traffic_raw_max_records_day'],
    raw: mkRaw({
      budget: 1_000_000,
      stored_today: 1_000_000,
      dropped_today: 204_113,
      over_budget: true,
    }),
  });
  const withStore: Route = (m, url) => {
    if (m === 'GET' && url === '/api/cloud/traffic/sources')
      return { status: 200, body: { items: [stored, cwlSource, over] } };
    if (m === 'GET' && url === '/api/flows/search/records/status?source=cloud')
      return { status: 200, body: recordsStatus };
    return undefined;
  };

  it('OFF everywhere: the column says Off and the records status is not requested', async () => {
    const calls = mockAwsFetch(routes());
    render(
      <Wrap>
        <FlowLogSourcesCard settings={settings()} />
      </Wrap>,
    );
    const r = await row('central-logs');
    expect(r.querySelector('[data-raw-store="off"]')?.textContent).toBe('Off');
    expect(screen.getByRole('columnheader', { name: 'Records for search' })).toBeInTheDocument();
    expect(screen.queryByTestId('record-store-line')).toBeNull();
    expect(calls.some((c) => c.url.includes('/records/status'))).toBe(false);
  });

  it('stored today, size, the over-budget chip with the reason text, and the record store line', async () => {
    mockAwsFetch(routes(withStore));
    render(
      <Wrap>
        <FlowLogSourcesCard settings={settings()} />
      </Wrap>,
    );
    const r = await row('central-logs');
    expect(within(r).getByTestId('raw-stored-today').textContent).toBe(
      'Stored today: 412k records',
    );
    expect(within(r).getByTestId('raw-size').textContent).toContain('Space: about 640');
    expect(within(r).queryByTestId('raw-over-budget')).toBeNull();
    const b = await row('busy-logs');
    expect(within(b).getByTestId('raw-over-budget').textContent).toContain('Daily budget reached');
    expect(within(b).getByTestId('health-reasons').textContent).toContain(
      'Daily record budget reached',
    );
    expect(within(b).getByTestId('health-reasons').textContent).toContain(
      'cloud_traffic_raw_max_records_day',
    );
    const line = await screen.findByTestId('record-store-line');
    expect(line.textContent).toContain('PostgreSQL (daily partitions)');
    expect(line.textContent).toContain('kept 72 h');
  });

  it('Hebrew: the column and the over-budget chip', async () => {
    const { default: i18n } = await import('../../i18n');
    await i18n.changeLanguage('he');
    try {
      mockAwsFetch(routes(withStore));
      render(
        <Wrap>
          <FlowLogSourcesCard settings={settings()} />
        </Wrap>,
      );
      const b = await row('busy-logs');
      expect(within(b).getByTestId('raw-over-budget').textContent).toContain('התקציב היומי נוצל');
      expect(screen.getByRole('columnheader', { name: 'רשומות לחיפוש' })).toBeInTheDocument();
    } finally {
      await i18n.changeLanguage('en');
    }
  });
});
