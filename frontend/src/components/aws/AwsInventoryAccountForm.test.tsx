import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '../../i18n';
import type { CloudAccount, CloudTestResult } from '../../api/typesAwsInventory';
import { Wrap } from '../../test/v13';
import { mkConn, mockAwsFetch, type Route } from '../../test/aws';
import { AwsInventoryAccountForm } from './AwsInventoryAccountForm';
import { expectEveryFieldHasHelp, HelpOn } from '../../test/help';

afterEach(() => vi.unstubAllGlobals());

const ROLE = 'arn:aws:iam::222222222222:role/netmon-inventory';
const conns = [
  mkConn(1, 'Default', { is_default: true, auth_mode: 'access_key' }),
  mkConn(2, 'Other', { auth_mode: 'access_key' }),
];

const stored: CloudAccount = {
  id: 7,
  account_id: '222222222222',
  name: 'prod',
  connection_id: 2,
  access: { mode: 'assume_role', role_arn: ROLE, external_id_set: true },
  regions: ['eu-west-1', 'us-east-1'],
  all_regions: false,
  enabled: true,
  device_id: null,
  status: {},
  last_test: null,
};

function routes(extra: Route = () => undefined): Route {
  return (m, url, body) => {
    const r = extra(m, url, body);
    if (r) return r;
    if (m === 'GET' && url === '/api/cloud/connections') return { status: 200, body: conns };
    if (m === 'POST' && url === '/api/cloud/accounts')
      return { status: 201, body: { ...stored, id: 9 } };
    if (m === 'PATCH' && url === '/api/cloud/accounts/7') return { status: 200, body: stored };
    return undefined;
  };
}

function renderForm(account: CloudAccount | null, onSaved = vi.fn()) {
  render(
    <Wrap>
      <AwsInventoryAccountForm account={account} onClose={() => undefined} onSaved={onSaved} />
    </Wrap>,
  );
  return onSaved;
}

const form = () => document.getElementById('inv-account-form') as HTMLFormElement;
const input = (id: string) => screen.getByTestId(id) as HTMLInputElement;
const type = (id: string, value: string) => fireEvent.change(input(id), { target: { value } });

async function connectionsLoaded() {
  await waitFor(() =>
    expect(within(screen.getByTestId('access-connection')).getByText('Other')).toBeTruthy(),
  );
}

describe('[1.10] AWS inventory account form', () => {
  it('Add AWS account: the shared access block never names Bedrock', async () => {
    mockAwsFetch(routes());
    renderForm(null);
    await connectionsLoaded();
    const access = screen.getByTestId('aws-access');
    expect(access.textContent).toContain('How to reach AWS');
    expect(document.body.textContent).not.toMatch(/bedrock/i);
  });

  it('Account ID must be 12 digits; nothing is sent until it is', async () => {
    const calls = mockAwsFetch(routes());
    renderForm(null);
    await connectionsLoaded();
    type('inv-account-id', '12345');
    type('inv-name', 'prod');
    type('inv-regions', 'eu-west-1');
    fireEvent.submit(form());
    expect(
      (await screen.findByText('An Account ID is exactly 12 digits.')).closest('[data-error]'),
    ).toHaveAttribute('data-error', 'account_id');
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
    type('inv-account-id', '12345678901a');
    fireEvent.submit(form());
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
    type('inv-account-id', '123456789012');
    expect(screen.queryByText('An Account ID is exactly 12 digits.')).toBeNull();
  });

  it('All enabled regions disables the region list (and no region is required)', async () => {
    const calls = mockAwsFetch(routes());
    renderForm(null);
    await connectionsLoaded();
    type('inv-account-id', '123456789012');
    type('inv-name', 'prod');
    fireEvent.submit(form());
    expect(await screen.findByText(/Enter at least one region/)).toBeInTheDocument();
    expect(input('inv-regions')).not.toBeDisabled();
    fireEvent.click(screen.getByLabelText('All enabled regions'));
    expect(input('inv-regions')).toBeDisabled();
    fireEvent.submit(form());
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(calls.find((c) => c.method === 'POST')?.body).toMatchObject({
      all_regions: true,
      regions: [],
    });
  });

  it('a bad region code is flagged', async () => {
    mockAwsFetch(routes());
    renderForm(null);
    await connectionsLoaded();
    type('inv-regions', 'eu-west-1, Ireland');
    expect(await screen.findByText(/Not a valid region code/)).toBeInTheDocument();
  });

  it('POST body shape (assume a role with an ExternalId, regions split on commas and lines)', async () => {
    const calls = mockAwsFetch(routes());
    const onSaved = renderForm(null);
    await connectionsLoaded();
    type('inv-account-id', ' 123456789012 ');
    type('inv-name', ' prod ');
    fireEvent.change(screen.getByTestId('access-connection'), { target: { value: '2' } });
    fireEvent.click(screen.getByTestId('access-assume_role'));
    type('access-role-arn', ROLE);
    type('inv-external-id', 'ext-1234567890');
    type('inv-regions', 'eu-west-1,\nus-east-1 eu-west-1');
    fireEvent.click(screen.getByRole('switch', { name: 'Enabled' }));
    fireEvent.submit(form());
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({
      account_id: '123456789012',
      name: 'prod',
      connection_id: 2,
      access: { mode: 'assume_role', role_arn: ROLE, external_id: 'ext-1234567890' },
      regions: ['eu-west-1', 'us-east-1'],
      all_regions: false,
      enabled: false,
      device_id: null,
    });
  });

  it('POST with the default connection and direct access sends nulls', async () => {
    const calls = mockAwsFetch(routes());
    renderForm(null);
    await connectionsLoaded();
    type('inv-account-id', '123456789012');
    type('inv-name', 'prod');
    type('inv-regions', 'eu-west-1');
    fireEvent.submit(form());
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(calls.find((c) => c.method === 'POST')?.body).toMatchObject({
      connection_id: null,
      access: { mode: 'direct', role_arn: null, external_id: null },
    });
  });

  it('edit: the ExternalId is never shown; untouched → omitted from the PATCH', async () => {
    const calls = mockAwsFetch(routes());
    renderForm(stored);
    await connectionsLoaded();
    expect(input('inv-external-id').value).toBe('');
    expect(screen.getByTestId('inv-external-id-set').textContent).toBe('Set');
    expect(input('inv-regions').value).toBe('eu-west-1, us-east-1');
    type('inv-name', 'prod-2');
    fireEvent.submit(form());
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    const body = calls.find((c) => c.method === 'PATCH')?.body as Record<string, unknown>;
    expect(body.name).toBe('prod-2');
    expect(body.access).toEqual({ mode: 'assume_role', role_arn: ROLE });
    expect('external_id' in (body.access as object)).toBe(false);
    expect('device_id' in body).toBe(false);
  });

  it('edit: Clear sends external_id null; a new value replaces it', async () => {
    const calls = mockAwsFetch(routes());
    renderForm(stored);
    await connectionsLoaded();
    fireEvent.click(screen.getByLabelText('Clear the stored ExternalId'));
    expect(input('inv-external-id')).toBeDisabled();
    expect(screen.getByTestId('inv-external-id-set').textContent).toBe('Will be cleared');
    fireEvent.submit(form());
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect((calls.find((c) => c.method === 'PATCH')?.body as { access: object }).access).toEqual({
      mode: 'assume_role',
      role_arn: ROLE,
      external_id: null,
    });
  });

  it('edit: a typed ExternalId is sent', async () => {
    const calls = mockAwsFetch(routes());
    renderForm(stored);
    await connectionsLoaded();
    type('inv-external-id', 'new-external-id-1');
    fireEvent.submit(form());
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(
      (calls.find((c) => c.method === 'PATCH')?.body as { access: { external_id: string } }).access
        .external_id,
    ).toBe('new-external-id-1');
  });

  it('422 details are shown at their fields', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/accounts'
          ? {
              status: 422,
              body: {
                error: {
                  code: 'validation_error',
                  message: 'invalid',
                  details: [
                    { loc: ['body', 'regions', 0], msg: 'unknown region me-mars-1' },
                    { loc: ['body', 'access', 'role_arn'], msg: 'role not in this account' },
                  ],
                },
              },
            }
          : undefined,
      ),
    );
    renderForm(null);
    await connectionsLoaded();
    type('inv-account-id', '123456789012');
    type('inv-name', 'prod');
    type('inv-regions', 'me-mars-1');
    fireEvent.submit(form());
    const regionErr = await screen.findByText('unknown region me-mars-1');
    expect(regionErr.getAttribute('data-error')).toBe('regions');
    expect(screen.getByText('role not in this account').getAttribute('data-error')).toBe(
      'role_arn',
    );
  });

  it('409 conflict: the duplicate account is shown at the Account ID', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/accounts'
          ? {
              status: 409,
              body: { error: { code: 'conflict', message: 'exists', details: null } },
            }
          : undefined,
      ),
    );
    renderForm(null);
    await connectionsLoaded();
    type('inv-account-id', '123456789012');
    type('inv-name', 'prod');
    type('inv-regions', 'eu-west-1');
    fireEvent.submit(form());
    expect(
      (await screen.findByText('An account with this Account ID already exists.')).getAttribute(
        'data-error',
      ),
    ).toBe('account_id');
  });
});

const step = (name: string, ok = true, extra: Record<string, unknown> = {}) => ({
  step: name,
  hop: null,
  ok,
  detail: ok ? 'ok' : 'failed',
  ms: 3,
  error_code: null,
  hints: [],
  ...extra,
});

const okWithMissing: CloudTestResult = {
  ok: true,
  steps: [
    step('config'),
    step('credentials'),
    step('identity'),
    step('account'),
    step('regions'),
    step('ec2:eu-west-1'),
    step('permissions', true, {
      hints: [
        {
          code: 'missing_action',
          text: 'server text',
          values: { action: 'ec2:DescribeNatGateways', role_arn: ROLE },
        },
      ],
    }),
  ] as CloudTestResult['steps'],
  warnings: ['missing:ec2:DescribeNatGateways'],
  error: null,
  identity: { account: '222222222222', arn: `${ROLE}/session` },
  hop_identity: null,
  regions: ['eu-west-1', 'us-east-1'],
  missing: ['ec2:DescribeNatGateways'],
};

const mismatch: CloudTestResult = {
  ok: false,
  steps: [
    step('config'),
    step('identity'),
    step('account', false, {
      detail: 'identity account 999999999999',
      error_code: 'account_mismatch',
      hints: [
        {
          code: 'account_mismatch',
          text: 'server text',
          values: { got: '999999999999', account: '123456789012' },
        },
      ],
    }),
  ] as CloudTestResult['steps'],
  warnings: [],
  error: { code: 'account_mismatch', message: 'got 999999999999' },
  identity: { account: '999999999999', arn: 'arn:aws:iam::999999999999:user/x' },
  hop_identity: null,
  regions: [],
  missing: [],
};

describe('[1.10] AWS inventory account form: Test', () => {
  it('a saved account sends its row id and the PATCH body (ExternalId untouched → omitted)', async () => {
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/test'
          ? { status: 200, body: okWithMissing }
          : undefined,
      ),
    );
    renderForm(stored);
    await connectionsLoaded();
    type('inv-name', 'prod-2');
    fireEvent.click(screen.getByTestId('inv-test'));
    const res = await screen.findByTestId('inv-test-result');
    const body = calls.find((c) => c.url === '/api/cloud/test')?.body as {
      account_id: number;
      account: Record<string, unknown>;
    };
    expect(body).toEqual({
      account_id: 7,
      account: {
        account_id: '222222222222',
        name: 'prod-2',
        connection_id: 2,
        access: { mode: 'assume_role', role_arn: ROLE },
        regions: ['eu-west-1', 'us-east-1'],
        all_regions: false,
        enabled: true,
      },
    });
    // nothing was saved
    expect(calls.some((c) => c.method === 'PATCH')).toBe(false);
    // the shared step list, with the inventory's own steps in words
    const steps = within(res).getByTestId('test-steps');
    expect(steps.querySelectorAll('li[data-step]')).toHaveLength(7);
    expect(steps.querySelector('[data-step="ec2:eu-west-1"]')?.textContent).toContain(
      'EC2 in eu-west-1',
    );
    expect(steps.querySelector('[data-step="permissions"]')?.textContent).toContain('Permissions');
    // a missing action: a warning (not a failure), with the action; success with warnings
    const w = res.querySelector('[data-warning="missing:ec2:DescribeNatGateways"]');
    expect(w?.textContent).toContain('Missing permission: ec2:DescribeNatGateways');
    expect(w?.className).toContain('text-status-warning');
    expect(res.getAttribute('data-ok')).toBe('true');
    expect(within(res).getByTestId('inv-test-ok').textContent).toContain('with the warnings');
    // the hint in words, with its values
    const hint = res.querySelector('[data-hint="missing_action"]')!;
    expect(hint.textContent).toContain('lacks');
    expect(hint.querySelector('[data-value="action"]')?.textContent).toBe(
      'ec2:DescribeNatGateways',
    );
    expect(within(res).getByTestId('inv-test-regions').textContent).toBe('eu-west-1, us-east-1');
  });

  it('a new account sends only the full account; account_mismatch is explained', async () => {
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/test' ? { status: 200, body: mismatch } : undefined,
      ),
    );
    renderForm(null);
    await connectionsLoaded();
    type('inv-account-id', '123456789012');
    type('inv-name', 'prod');
    type('inv-regions', 'eu-west-1');
    fireEvent.click(screen.getByTestId('inv-test'));
    const res = await screen.findByTestId('inv-test-result');
    expect(calls.find((c) => c.url === '/api/cloud/test')?.body).toEqual({
      account: {
        account_id: '123456789012',
        name: 'prod',
        connection_id: null,
        access: { mode: 'direct', role_arn: null, external_id: null },
        regions: ['eu-west-1'],
        all_regions: false,
        enabled: true,
      },
    });
    expect(calls.some((c) => c.method === 'POST' && c.url === '/api/cloud/accounts')).toBe(false);
    expect(res.getAttribute('data-ok')).toBe('false');
    const failed = res.querySelector('[data-step="account"]')!;
    expect(failed.getAttribute('data-ok')).toBe('false');
    expect(failed.textContent).toContain('The credentials belong to another AWS account');
    expect(res.querySelector('[data-test-error="account_mismatch"]')?.textContent).toContain(
      'The credentials belong to another AWS account',
    );
    const hint = res.querySelector('[data-hint="account_mismatch"]')!;
    expect(hint.textContent).toContain('999999999999');
    expect(hint.querySelector('[data-value="got"]')?.textContent).toBe('999999999999');
    expect(within(res).queryByTestId('inv-test-ok')).toBeNull();
  });

  it('an invalid form is not tested', async () => {
    const calls = mockAwsFetch(routes());
    renderForm(null);
    await connectionsLoaded();
    type('inv-account-id', '123');
    fireEvent.click(screen.getByTestId('inv-test'));
    expect(await screen.findByText('An Account ID is exactly 12 digits.')).toBeTruthy();
    expect(calls.some((c) => c.url === '/api/cloud/test')).toBe(false);
  });

  it('429: the shared rate-limit message', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/test'
          ? {
              status: 429,
              body: { error: { code: 'rate_limited', message: 'slow down', details: null } },
            }
          : undefined,
      ),
    );
    renderForm(stored);
    await connectionsLoaded();
    fireEvent.click(screen.getByTestId('inv-test'));
    expect((await screen.findByTestId('test-rate-limited')).textContent).toContain(
      'Too many connection tests',
    );
  });

  it('the last test of a saved account is shown', async () => {
    mockAwsFetch(routes());
    renderForm({
      ...stored,
      last_test: {
        ok: false,
        at: '2026-12-01T10:00:00Z',
        by: 'admin',
        error_code: 'aws_ec2_access_denied',
        account: '222222222222',
        missing: [],
      },
    });
    const lt = await screen.findByTestId('inv-last-test');
    expect(lt.textContent).toContain('Last test: failed (aws_ec2_access_denied)');
    expect(lt.textContent).toContain('admin');
  });
});

describe('[help] AwsInventoryAccountForm: every field has its (i) help', () => {
  it('edit, with a role hop and a stored ExternalId (Clear shown)', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap>
        <HelpOn>
          <AwsInventoryAccountForm account={stored} onClose={() => undefined} onSaved={vi.fn()} />
        </HelpOn>
      </Wrap>,
    );
    await connectionsLoaded();
    expect(screen.getByTestId('inv-external-id')).toBeTruthy();
    // account id, name, connection, access mode (radios), role ARN, ExternalId, Clear, all regions,
    // regions, enabled
    const r = expectEveryFieldHasHelp(form());
    expect(r.covered).toBe(r.fields);
    for (const k of [
      'accountId',
      'name',
      'externalId',
      'externalIdClear',
      'allRegions',
      'regions',
      'enabled',
    ])
      expect(form().querySelector(`[data-helptip="help.awsInventory.${k}"]`), k).toBeTruthy();
    // the access block keeps its own shared help (not duplicated)
    expect(form().querySelector('[data-helptip="help.awsAccess.connection"]')).toBeTruthy();
    expect(form().querySelector('[data-helptip="help.awsAccess.mode"]')).toBeTruthy();
  });

  it('new account, no role hop', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap>
        <HelpOn>
          <AwsInventoryAccountForm account={null} onClose={() => undefined} onSaved={vi.fn()} />
        </HelpOn>
      </Wrap>,
    );
    await connectionsLoaded();
    const r = expectEveryFieldHasHelp(form());
    expect(r.covered).toBe(r.fields);
  });
});
