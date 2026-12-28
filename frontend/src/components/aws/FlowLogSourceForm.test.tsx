import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '../../i18n';
import { Wrap } from '../../test/v13';
import { mkConn, mockAwsFetch, type Route } from '../../test/aws';
import {
  cwlSource,
  failedListTest,
  mkRaw,
  mkSource,
  okTest,
  okTestWithEstimate,
} from '../../test/flowLogs';
import { FlowLogSourceForm } from './FlowLogSourceForm';
import { expectEveryFieldHasHelp, HelpOn } from '../../test/help';

afterEach(() => vi.unstubAllGlobals());

const conns = [mkConn(1, 'Default', { is_default: true, region: 'eu-west-1' })];
function routes(extra: Route = () => undefined): Route {
  return (m, url, body) =>
    extra(m, url, body) ??
    (m === 'GET' && url === '/api/aws/connections' ? { status: 200, body: conns } : undefined);
}

const type = (id: string, value: string) =>
  fireEvent.change(screen.getByTestId(id), { target: { value } });

function renderForm(props: Partial<Parameters<typeof FlowLogSourceForm>[0]> = {}) {
  const onSaved = vi.fn();
  render(
    <Wrap>
      <FlowLogSourceForm
        source={null}
        requireTest
        onClose={() => undefined}
        onSaved={onSaved}
        {...props}
      />
    </Wrap>,
  );
  return onSaved;
}

describe('[1.10.0] FlowLogSourceForm', () => {
  it('validation: required fields, the prefix rule and the bucket owner; hints of the fields', async () => {
    mockAwsFetch(routes());
    renderForm();
    const form = await screen.findByTestId('flowlog-source-form');
    expect(form.textContent).toContain('The part before AWSLogs/');
    expect(screen.getByTestId('flowlog-save')).toBeDisabled();
    type('flowlog-name', 'central-logs');
    type('flowlog-region', 'eu-west-1');
    type('flowlog-bucket', 'example-flow-logs');
    type('flowlog-bucket-owner', '1234');
    type('flowlog-prefix', 'central/AWSLogs/');
    expect(form.querySelector('[data-error="account"]')).toBeTruthy();
    expect(form.querySelector('[data-error="prefixAwsLogs"]')?.textContent).toContain(
      'Leave out AWSLogs/',
    );
    type('flowlog-bucket-owner', '123456789010');
    type('flowlog-prefix', 'central/');
    // a disabled new source needs no Test
    await waitFor(() => expect(screen.getByTestId('flowlog-save')).not.toBeDisabled());
  });

  it('test_required: an enabled source saves only after a successful Test, with its test_id', async () => {
    const calls = mockAwsFetch(
      routes((m, url) => {
        if (m === 'POST' && url === '/api/aws/flowlogs/test') return { status: 200, body: okTest };
        if (m === 'POST' && url === '/api/aws/flowlogs/sources')
          return { status: 201, body: mkSource(9) };
        return undefined;
      }),
    );
    const onSaved = renderForm();
    await screen.findByTestId('flowlog-source-form');
    type('flowlog-name', 'central-logs');
    type('flowlog-region', 'eu-west-1');
    type('flowlog-bucket', 'example-flow-logs');
    type('flowlog-bucket-owner', '123456789010');
    type('flowlog-prefix', 'central');
    fireEvent.click(screen.getByLabelText('Enabled'));
    expect(screen.getByTestId('flowlog-needs-test')).toBeInTheDocument();
    expect(screen.getByTestId('flowlog-save')).toBeDisabled();
    fireEvent.click(screen.getByTestId('flowlog-test'));
    const result = await screen.findByTestId('flowlog-test-result');
    expect(result.getAttribute('data-ok')).toBe('true');
    // the Detected panel and the optional DescribeFlowLogs warning
    expect(within(result).getByTestId('flowlog-detected').textContent).toContain(
      'from the file header',
    );
    expect(result.querySelector('[data-warning="describe_denied"]')).toBeTruthy();
    expect(result.querySelector('[data-step="describe_flow_logs"]')?.textContent).toContain(
      'DescribeFlowLogs',
    );
    await waitFor(() => expect(screen.getByTestId('flowlog-save')).not.toBeDisabled());
    fireEvent.click(screen.getByTestId('flowlog-save'));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const test = calls.find((c) => c.url === '/api/aws/flowlogs/test')!.body as {
      source_id: null;
      source: Record<string, unknown>;
    };
    expect(test.source_id).toBeNull();
    expect(test.source).toMatchObject({ bucket: 'example-flow-logs', prefix: 'central/' });
    const created = calls.find((c) => c.url === '/api/aws/flowlogs/sources')!.body;
    expect(created).toMatchObject({ enabled: true, test_id: 't_5f0c', prefix: 'central/' });
  });

  it('a changed bucket invalidates the Test; the server 422 test_required is explained', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'PATCH' && url === '/api/aws/flowlogs/sources/1'
          ? {
              status: 422,
              body: {
                error: {
                  code: 'test_required',
                  message: 'x',
                  details: [{ source_id: 1, reason: 'changed' }],
                },
              },
            }
          : undefined,
      ),
    );
    renderForm({ source: mkSource(1), requireTest: false });
    await screen.findByTestId('flowlog-source-form');
    type('flowlog-bucket', 'other-bucket');
    fireEvent.click(screen.getByTestId('flowlog-save'));
    expect((await screen.findByTestId('flowlog-test-required')).textContent).toContain(
      'changed since the last successful Test',
    );
  });

  it('a failing Test shows the failing step with its hint and values', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/aws/flowlogs/test'
          ? { status: 200, body: failedListTest }
          : undefined,
      ),
    );
    renderForm({ source: mkSource(1) });
    await screen.findByTestId('flowlog-source-form');
    fireEvent.click(screen.getByTestId('flowlog-test'));
    const r = await screen.findByTestId('flowlog-test-result');
    expect(r.getAttribute('data-ok')).toBe('false');
    const hint = r.querySelector('[data-hint="s3_list_permission"]')!;
    expect(hint.textContent).toContain('arn:aws:s3:::');
    expect(hint.querySelector('[data-value="prefix"]')?.textContent).toBe('central/AWSLogs/*');
    expect(r.textContent).toContain('S3 refused the request');
  });

  it('CloudWatch Logs: field list, missing fields warning, CWL limits and the re-read factor', async () => {
    const calls = mockAwsFetch(
      routes((m) => (m === 'PATCH' ? { status: 200, body: cwlSource } : undefined)),
    );
    renderForm({ source: cwlSource });
    await screen.findByTestId('flowlog-cwl');
    expect(screen.queryByTestId('flowlog-s3')).toBeNull();
    expect(screen.getByTestId('fields-missing').textContent).toContain('packets');
    type('flowlog-fields', '${version} ${srcaddr} ${dstaddr} ${bytes} ${packets} ${start} ${end}');
    expect(screen.queryByTestId('fields-missing')).toBeNull();
    expect(screen.getByTestId('cwl-rereads').textContent).toContain('5 times');
    expect(screen.getByTestId('flowlog-cwl_overlap_s')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('flowlog-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.find((c) => c.method === 'PATCH')!.body).toMatchObject({
      destination: 'cwl',
      log_group: '/aws/vpc/flowlogs',
      fields: '${version} ${srcaddr} ${dstaddr} ${bytes} ${packets} ${start} ${end}',
      bucket: null,
    });
  });

  it('Expected IAM policies: fetched when opened, copy buttons per part', async () => {
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/aws/flowlogs/policies'
          ? {
              status: 200,
              body: {
                reader_policy: { Version: '2012-10-17', Statement: [] },
                bucket_policy: null,
                hop_caller_policy: null,
                hop_trust_policy: { Version: '2012-10-17', Statement: [] },
                notes: ["bucket_policy: the bucket owner equals the reader's account"],
              },
            }
          : undefined,
      ),
    );
    renderForm({ source: mkSource(1) });
    const panel = await screen.findByTestId('flowlog-policies');
    expect(calls.some((c) => c.url === '/api/aws/flowlogs/policies')).toBe(false);
    (panel as HTMLDetailsElement).open = true;
    fireEvent(panel, new Event('toggle'));
    await waitFor(() => expect(panel.querySelector('[data-policy="reader_policy"]')).toBeTruthy());
    expect(panel.querySelector('[data-policy="bucket_policy"]')).toBeNull();
    expect(within(panel).getByTestId('copy-hop_trust_policy')).toBeInTheDocument();
    expect(calls.find((c) => c.url === '/api/aws/flowlogs/policies')!.body).toMatchObject({
      source_id: 1,
      source: { bucket: 'example-flow-logs' },
    });
  });
});

describe('[help] FlowLogSourceForm: every field has its (i) help', () => {
  for (const [what, source] of [
    ['S3', mkSource(1)],
    ['CloudWatch Logs', cwlSource],
  ] as const) {
    it(`${what}, with a role hop`, async () => {
      mockAwsFetch(routes());
      render(
        <Wrap>
          <HelpOn>
            <FlowLogSourceForm
              source={source}
              requireTest
              onClose={() => undefined}
              onSaved={() => undefined}
            />
          </HelpOn>
        </Wrap>,
      );
      await screen.findByTestId(what === 'S3' ? 'flowlog-s3' : 'flowlog-cwl');
      fireEvent.click(screen.getByTestId('access-assume_role'));
      const form = screen.getByTestId('flowlog-source-form');
      const r = expectEveryFieldHasHelp(form);
      expect(r.covered).toBe(r.fields);
      // + [1.10.0 search] Store records for search
      expect(r.fields).toBe(22);
    });
  }
});

describe('[1.10.0 search] A: Store records for search in the source form', () => {
  it('OFF by default; "Run Test" until a Test, then the estimate; turning it on is saved', async () => {
    const calls = mockAwsFetch(
      routes((m, url) => {
        if (m === 'POST' && url === '/api/aws/flowlogs/test')
          return { status: 200, body: okTestWithEstimate };
        if (m === 'PATCH' && url === '/api/aws/flowlogs/sources/1')
          return { status: 200, body: mkSource(1, { raw_store: true }) };
        return undefined;
      }),
    );
    renderForm({ source: mkSource(1), requireTest: false });
    const box = await screen.findByTestId('flowlog-raw-store');
    const toggle = within(box).getByLabelText('Store records for search') as HTMLInputElement;
    expect(toggle.checked).toBe(false);
    expect(box.getAttribute('data-on')).toBe('false');
    expect(within(box).getByTestId('flowlog-estimate-none').textContent).toBe(
      'Run Test to see the estimated volume.',
    );
    fireEvent.click(screen.getByTestId('flowlog-test'));
    const est = await within(box).findByTestId('flowlog-estimate');
    expect(est.textContent).toContain('Estimated volume: about 1.2M records a day');
    expect(est.textContent).toContain('at 72 h retention');
    expect(within(est).getByTestId('estimate-partial').textContent).toContain('one partition');
    expect(within(est).getByTestId('estimate-budget').textContent).toContain('200k');
    // the Detected panel shows it too
    expect(screen.getByTestId('flowlog-detected').textContent).toContain('Volume for search');
    fireEvent.click(toggle);
    fireEvent.click(screen.getByTestId('flowlog-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.find((c) => c.method === 'PATCH')!.body).toMatchObject({ raw_store: true });
  });

  it('a new source is created with raw_store false unless turned on; the toggle is never blocked', async () => {
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/aws/flowlogs/sources'
          ? { status: 201, body: mkSource(9) }
          : undefined,
      ),
    );
    renderForm();
    await screen.findByTestId('flowlog-source-form');
    type('flowlog-name', 'central-logs');
    type('flowlog-region', 'eu-west-1');
    type('flowlog-bucket', 'example-flow-logs');
    type('flowlog-bucket-owner', '123456789010');
    expect(screen.getByLabelText('Store records for search')).not.toBeDisabled();
    await waitFor(() => expect(screen.getByTestId('flowlog-save')).not.toBeDisabled());
    fireEvent.click(screen.getByTestId('flowlog-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(calls.find((c) => c.method === 'POST')!.body).toMatchObject({ raw_store: false });
  });

  it('the usage of a storing source: stored today, budget, dropped today', async () => {
    mockAwsFetch(routes());
    renderForm({
      source: mkSource(1, {
        raw_store: true,
        raw: mkRaw({ budget: 1_000_000, dropped_today: 5000, over_budget: true }),
      }),
      requireTest: false,
    });
    const u = await screen.findByTestId('raw-usage');
    expect(u.textContent).toContain('Stored today: 412k records');
    expect(u.textContent).toContain('1M');
    expect(within(u).getByTestId('raw-dropped').textContent).toBe(
      'Daily budget reached: 5k records were not stored for search today (the summaries are complete).',
    );
  });

  it('[1.10.0] a long list shows 50 chips and counts the rest (+N more), never drops them silently', async () => {
    mockAwsFetch(routes());
    renderForm();
    await screen.findByTestId('flowlog-source-form');
    const ids = Array.from({ length: 53 }, (_, i) => `fl-${String(i).padStart(17, '0')}`);
    type('flowlog-ids', ids.join(', '));
    const more = screen.getByTestId('flowlog-ids-more');
    expect(more.textContent).toBe('+3 more');
    const chips = more.parentElement!.querySelectorAll('span');
    expect(chips.length).toBe(51); // 50 chips + the count
    expect(screen.getByTestId('flowlog-ids')).toHaveValue(ids.join(', ')); // all kept
    type('flowlog-ids', ids.slice(0, 50).join(', '));
    expect(screen.queryByTestId('flowlog-ids-more')).toBeNull();
  });
});
