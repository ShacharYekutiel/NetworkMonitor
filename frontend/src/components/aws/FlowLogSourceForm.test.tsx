import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '../../i18n';
import { Wrap } from '../../test/v13';
import { mkConn, mockAwsFetch, type Route } from '../../test/aws';
import { cwlSource, failedListTest, mkSource, okTest } from '../../test/flowLogs';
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
      expect(r.fields).toBe(21);
    });
  }
});
