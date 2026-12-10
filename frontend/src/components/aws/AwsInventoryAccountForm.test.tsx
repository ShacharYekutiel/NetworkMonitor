import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '../../i18n';
import type { CloudAccount } from '../../api/typesAwsInventory';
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
    if (m === 'GET' && url === '/api/aws/connections') return { status: 200, body: conns };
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
