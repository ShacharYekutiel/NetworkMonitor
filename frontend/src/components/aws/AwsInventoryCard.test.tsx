import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '../../i18n';
import type { Settings } from '../../api/types';
import type { CloudAccount, CloudInventoryStatus } from '../../api/typesAwsInventory';
import { adminUser, authRoutes, Wrap } from '../../test/v13';
import { mkConn, mockAwsFetch, type Route } from '../../test/aws';
import { CloudTab as AwsTab } from '../cloud/CloudTab';
import { AwsInventoryCard, inventoryBusy } from './AwsInventoryCard';
import { expectEveryFieldHasHelp, HelpOn } from '../../test/help';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const settings = (extra: Record<string, unknown> = {}) =>
  ({
    feature_cloud_inventory_enabled: true,
    cloud_inventory_interval_min: 15,
    cloud_change_retention_days: 180,
    cloud_deleted_keep_days: 30,
    cloud_inventory_max_pages: 200,
    cloud_inventory_concurrency: 4,
    cloud_inventory_max_row_kb: 256,
    cloud_inventory_max_page_mb: 64,
    cloud_inventory_tag_keys: ['Name'],
    ...extra,
  }) as unknown as Settings;

function mkAccount(id: number, extra: Partial<CloudAccount> = {}): CloudAccount {
  return {
    id,
    account_id: `11111111111${id}`,
    name: `acct-${id}`,
    connection_id: null,
    access: { mode: 'direct', role_arn: null, external_id_set: false },
    regions: ['eu-west-1'],
    all_regions: false,
    enabled: true,
    device_id: null,
    status: {},
    last_test: null,
    ...extra,
  };
}

const okAccount = mkAccount(1, {
  name: 'prod',
  regions: ['eu-west-1', 'us-east-1'],
  status: {
    error: null,
    last_refresh: '2026-12-01T10:00:00Z',
    regions: { 'eu-west-1': { ok: true, errors: {}, truncated: [] } },
  },
});
const partialAccount = mkAccount(2, {
  name: 'staging',
  all_regions: true,
  regions: [],
  status: {
    error: null,
    last_refresh: '2026-12-01T10:00:00Z',
    regions: {
      'eu-west-1': {
        ok: false,
        errors: { 'ec2:DescribeVpcs': 'UnauthorizedOperation' },
        truncated: ['subnet'],
      },
    },
  },
});
const mismatchAccount = mkAccount(3, {
  name: 'wrong',
  status: { error: 'account_mismatch', identity: { account: '999999999999' }, last_refresh: null },
});
const newAccount = mkAccount(4, { name: 'fresh' });

const idle: CloudInventoryStatus = { running: false, last_refresh: null, counts: {}, accounts: [] };

const conns = [mkConn(1, 'Default', { is_default: true, auth_mode: 'access_key' })];

function routes(extra: Route = () => undefined, status = idle): Route {
  return (m, url, body) => {
    const r = extra(m, url, body) ?? authRoutes(m, url);
    if (r) return r;
    if (m === 'GET' && url === '/api/cloud/connections') return { status: 200, body: conns };
    if (m === 'GET' && url === '/api/cloud/accounts')
      return {
        status: 200,
        body: [okAccount, partialAccount, mismatchAccount, newAccount],
      };
    if (m === 'GET' && url === '/api/cloud/status') return { status: 200, body: status };
    return undefined;
  };
}

async function row(accountId: string): Promise<HTMLElement> {
  let r: HTMLElement | null = null;
  await waitFor(() => {
    r = document.querySelector<HTMLElement>(`tr[data-account="${accountId}"]`);
    expect(r).toBeTruthy();
  });
  return r!;
}

async function adminRow(accountId: string): Promise<HTMLElement> {
  const r = await row(accountId);
  await waitFor(() => expect(within(r).queryByTestId('inv-edit')).toBeTruthy());
  return r;
}

describe('[1.10] Settings → AWS → AWS inventory', () => {
  // [1.11 stage I] the connections moved to /api/cloud/connections: nothing else under /api/cloud
  it('OFF: no inventory card and nothing under /api/cloud is requested', async () => {
    const calls = mockAwsFetch(routes());
    render(
      <Wrap>
        <AwsTab settings={settings({ feature_cloud_inventory_enabled: false })} />
      </Wrap>,
    );
    await waitFor(() => expect(calls.some((c) => c.url === '/api/cloud/connections')).toBe(true));
    expect(screen.queryByTestId('inv-card')).toBeNull();
    expect(screen.queryByText('AWS inventory')).toBeNull();
    expect(
      calls.some(
        (c) => c.url.startsWith('/api/cloud') && !c.url.startsWith('/api/cloud/connections'),
      ),
    ).toBe(false);
  });

  it('OFF with the setting absent (older server): nothing either', async () => {
    const calls = mockAwsFetch(routes());
    const s = settings();
    delete (s as unknown as Record<string, unknown>).feature_cloud_inventory_enabled;
    render(
      <Wrap>
        <AwsTab settings={s} />
      </Wrap>,
    );
    await waitFor(() => expect(calls.some((c) => c.url === '/api/cloud/connections')).toBe(true));
    expect(screen.queryByTestId('inv-card')).toBeNull();
    expect(
      calls.some((c) => c.url.includes('/cloud') && !c.url.startsWith('/api/cloud/connections')),
    ).toBe(false);
  });

  it('ON: the accounts table with regions, enabled, last refresh and status', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap auth>
        <AwsTab settings={settings()} />
      </Wrap>,
    );
    expect(await screen.findByText('AWS inventory')).toBeInTheDocument();
    const p = await row('111111111111');
    expect(p.textContent).toContain('prod');
    expect(p.textContent).toContain('eu-west-1, us-east-1');
    expect(p.textContent).toContain('Yes');
    expect(p.querySelector('[data-health="ok"]')?.textContent).toContain('OK');
    const s = await row('111111111112');
    expect(s.textContent).toContain('All enabled regions');
    expect(s.querySelector('[data-health="errors"]')?.textContent).toContain('Errors');
    const f = await row('111111111114');
    expect(f.querySelector('[data-health="never"]')?.textContent).toContain('Not refreshed yet');
    expect(f.textContent).toContain('—');
    expect((await adminRow('111111111111')).textContent).toContain('Refresh now');
    expect(screen.getByTestId('inv-add').textContent).toContain('Add account');
    expect(screen.getByTestId('inv-refresh-all').textContent).toBe('Refresh all now');
  });

  it('region error codes and truncated calls are listed; account_mismatch is explained', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    await row('111111111112');
    const d = document.querySelector('tr[data-account-details="111111111112"]')!;
    expect(d.querySelector('[data-region="eu-west-1"]')).toBeTruthy();
    expect(d.textContent).toContain('ec2:DescribeVpcs: UnauthorizedOperation');
    expect(d.querySelector('[data-truncated="eu-west-1"]')?.textContent).toContain('subnet');
    const m = document.querySelector('tr[data-account-details="111111111113"]')!;
    const err = m.querySelector('[data-account-error="account_mismatch"]')!;
    expect(err.textContent).toContain('The credentials belong to another AWS account');
    expect(err.textContent).toContain('999999999999');
    // healthy and never-refreshed accounts have no details row
    expect(document.querySelector('tr[data-account-details="111111111111"]')).toBeNull();
    expect(document.querySelector('tr[data-account-details="111111111114"]')).toBeNull();
  });

  it('an unknown account-level error gets the generic explanation', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'GET' && url === '/api/cloud/accounts'
          ? { status: 200, body: [mkAccount(5, { status: { error: 'weird_code' } })] }
          : undefined,
      ),
    );
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    const e = await screen.findByText(
      (_, el) => el?.getAttribute('data-account-error') === 'weird_code',
    );
    expect(e.textContent).toContain('The refresh of this account failed.');
  });

  it('empty state', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'GET' && url === '/api/cloud/accounts' ? { status: 200, body: [] } : undefined,
      ),
    );
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    expect(await screen.findByText(/No AWS accounts yet/)).toBeInTheDocument();
  });

  it('a viewer sees the table but no write buttons and no limits', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'GET' && url.startsWith('/api/auth/me')
          ? { status: 200, body: { user: { ...adminUser, role: 'viewer' } } }
          : undefined,
      ),
    );
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    const r = await row('111111111111');
    await waitFor(() => expect(r.textContent).toContain('OK'));
    expect(within(r).queryByTestId('inv-edit')).toBeNull();
    expect(within(r).queryByTestId('inv-row-test')).toBeNull();
    expect(screen.queryByTestId('inv-add')).toBeNull();
    expect(screen.queryByTestId('inv-refresh-all')).toBeNull();
    expect(screen.queryByTestId('inv-limits')).toBeNull();
  });

  it('Refresh now posts the account id; Refresh all posts {}', async () => {
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/refresh'
          ? { status: 202, body: { started: true } }
          : undefined,
      ),
    );
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    fireEvent.click(within(await adminRow('111111111111')).getByTestId('inv-refresh'));
    await waitFor(() =>
      expect(calls.filter((c) => c.url === '/api/cloud/refresh')).toHaveLength(1),
    );
    expect(calls.find((c) => c.url === '/api/cloud/refresh')?.body).toEqual({
      account_id: '111111111111',
    });
    fireEvent.click(screen.getByTestId('inv-refresh-all'));
    await waitFor(() =>
      expect(calls.filter((c) => c.url === '/api/cloud/refresh')).toHaveLength(2),
    );
    expect(calls.filter((c) => c.url === '/api/cloud/refresh')[1].body).toEqual({});
  });

  it('409 while a refresh runs shows the friendly message', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/refresh'
          ? {
              status: 409,
              body: { error: { code: 'conflict', message: 'refresh running', details: null } },
            }
          : undefined,
      ),
    );
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    fireEvent.click(within(await adminRow('111111111111')).getByTestId('inv-refresh'));
    expect((await screen.findByTestId('inv-refresh-running')).textContent).toContain(
      'A refresh is already running',
    );
    expect(screen.queryByText('refresh running')).toBeNull();
  });

  it('polls the status only while something is running or queued', async () => {
    expect(inventoryBusy(undefined)).toBe(false);
    expect(inventoryBusy(idle)).toBe(false);
    expect(inventoryBusy({ ...idle, running: true })).toBe(true);
    const queued = {
      id: 1,
      account_id: '111111111111',
      name: 'prod',
      enabled: true,
      running: false,
      queued: true,
      last_refresh: null,
      next_refresh: null,
      status: {},
    };
    expect(inventoryBusy({ ...idle, accounts: [queued] })).toBe(true);

    const busy: CloudInventoryStatus = { ...idle, running: true, accounts: [queued] };
    const calls = mockAwsFetch(routes(() => undefined, busy));
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    const r = await row('111111111111');
    await waitFor(() => expect(r.querySelector('[data-health="queued"]')).toBeTruthy());
    expect(screen.getByTestId('inv-busy')).toBeInTheDocument();
    const n = calls.filter((c) => c.url === '/api/cloud/status').length;
    await waitFor(
      () => expect(calls.filter((c) => c.url === '/api/cloud/status').length).toBeGreaterThan(n),
      { timeout: 12_000 },
    );
  }, 20_000);

  it('idle: the status is read once and not polled', async () => {
    const calls = mockAwsFetch(routes());
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    await row('111111111111');
    await new Promise((res) => setTimeout(res, 300));
    expect(calls.filter((c) => c.url === '/api/cloud/status')).toHaveLength(1);
    expect(screen.queryByTestId('inv-busy')).toBeNull();
  });

  it('Delete asks first, then deletes', async () => {
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'DELETE' && url === '/api/cloud/accounts/1' ? { status: 204 } : undefined,
      ),
    );
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    fireEvent.click(within(await adminRow('111111111111')).getByTestId('inv-delete'));
    expect(await screen.findByText(/Delete the account "prod"/)).toBeInTheDocument();
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);
    const dialog = screen.getByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE')).toBe(true));
  });

  it('Limits: saves the changed keys; tag keys one per line', async () => {
    const calls = mockAwsFetch(
      routes((m, url, body) =>
        m === 'PUT' && url === '/api/settings'
          ? { status: 200, body: { ...settings(), ...(body as object) } }
          : undefined,
      ),
    );
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    const limits = await screen.findByTestId('inv-limits');
    expect(limits.textContent).toContain('Range 5–1,440 · default 15');
    expect(limits.textContent).toContain('0 = no limit');
    expect((within(limits).getByTestId('inv-tag-keys') as HTMLTextAreaElement).value).toBe('Name');
    fireEvent.change(within(limits).getByTestId('inv-limit-cloud_inventory_interval_min'), {
      target: { value: '30' },
    });
    fireEvent.change(within(limits).getByTestId('inv-tag-keys'), {
      target: { value: 'Name\n  env  \n\naws:cloudformation:stack-name\nName' },
    });
    fireEvent.submit(limits);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({
      cloud_inventory_interval_min: 30,
      cloud_inventory_tag_keys: ['Name', 'env', 'aws:cloudformation:stack-name'],
    });
  });

  it('Limits: an out-of-range value or a bad tag key blocks saving', async () => {
    const calls = mockAwsFetch(routes());
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    const limits = await screen.findByTestId('inv-limits');
    fireEvent.change(within(limits).getByTestId('inv-limit-cloud_inventory_concurrency'), {
      target: { value: '65' },
    });
    fireEvent.submit(limits);
    fireEvent.change(within(limits).getByTestId('inv-limit-cloud_inventory_concurrency'), {
      target: { value: '8' },
    });
    fireEvent.change(within(limits).getByTestId('inv-tag-keys'), {
      target: { value: 'bad#key' },
    });
    expect(limits.querySelector('[data-error="tag_keys"]')).toBeTruthy();
    fireEvent.submit(limits);
    await new Promise((res) => setTimeout(res, 50));
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
  });
});

describe('[1.10] AWS inventory card: Test and the expected IAM policy', () => {
  const testedAccount = mkAccount(5, {
    name: 'tested',
    last_test: {
      ok: true,
      at: '2026-12-01T10:00:00Z',
      by: 'alice',
      error_code: null,
      account: '111111111115',
      missing: ['ec2:DescribeNatGateways', 'ec2:DescribeVpcEndpoints'],
    },
  });
  const withTested: Route = (m, url) =>
    m === 'GET' && url === '/api/cloud/accounts'
      ? { status: 200, body: [okAccount, testedAccount] }
      : undefined;

  it('the row Test posts the row id and shows the steps; the accounts are reread', async () => {
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/test'
          ? {
              status: 200,
              body: {
                ok: false,
                steps: [
                  {
                    step: 'ec2:eu-west-1',
                    hop: null,
                    ok: false,
                    detail: 'UnauthorizedOperation',
                    ms: 4,
                    error_code: 'aws_ec2_access_denied',
                    hints: [
                      {
                        code: 'ec2_refused',
                        text: 'server text',
                        values: {
                          action: 'ec2:DescribeVpcs',
                          aws_code: 'UnauthorizedOperation',
                          role_arn: 'arn:aws:iam::111111111111:role/r',
                        },
                      },
                    ],
                  },
                ],
                warnings: [],
                error: { code: 'aws_ec2_access_denied', message: 'UnauthorizedOperation' },
                identity: null,
                hop_identity: null,
                regions: ['eu-west-1'],
                missing: [],
              },
            }
          : undefined,
      ),
    );
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    fireEvent.click(within(await adminRow('111111111111')).getByTestId('inv-row-test'));
    const dlg = await screen.findByTestId('inv-test-dialog');
    expect(dlg.textContent).toContain('Test account "prod"');
    const before = calls.filter((c) => c.url === '/api/cloud/accounts').length;
    fireEvent.click(within(dlg).getByTestId('inv-test-run'));
    const res = await within(dlg).findByTestId('inv-test-result');
    expect(calls.find((c) => c.url === '/api/cloud/test')?.body).toEqual({ account_id: 1 });
    const st = res.querySelector('[data-step="ec2:eu-west-1"]')!;
    expect(st.getAttribute('data-ok')).toBe('false');
    expect(st.textContent).toContain('EC2 in eu-west-1');
    expect(st.textContent).toContain('AWS refused a read-only EC2 call');
    const hint = res.querySelector('[data-hint="ec2_refused"]')!;
    expect(hint.textContent).toContain('UnauthorizedOperation');
    expect(hint.querySelector('[data-value="aws_code"]')?.textContent).toBe(
      'UnauthorizedOperation',
    );
    await waitFor(() =>
      expect(calls.filter((c) => c.url === '/api/cloud/accounts').length).toBeGreaterThan(before),
    );
  });

  it('the row Test: 429 shows the shared rate-limit message', async () => {
    mockAwsFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/cloud/test'
          ? { status: 429, body: { error: { code: 'rate_limited', message: 'x', details: null } } }
          : undefined,
      ),
    );
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    fireEvent.click(within(await adminRow('111111111111')).getByTestId('inv-row-test'));
    fireEvent.click(
      within(await screen.findByTestId('inv-test-dialog')).getByTestId('inv-test-run'),
    );
    expect((await screen.findByTestId('test-rate-limited')).textContent).toContain(
      'Too many connection tests',
    );
  });

  it('the last test and its missing actions are shown in the details row', async () => {
    mockAwsFetch(routes(withTested));
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    await row('111111111115');
    const details = document.querySelector<HTMLElement>('tr[data-account-details="111111111115"]')!;
    const lt = within(details).getByTestId('inv-last-test');
    expect(lt.textContent).toContain('Last test: OK');
    expect(lt.textContent).toContain('alice');
    expect(within(details).getByTestId('inv-last-test-missing').textContent).toContain(
      'ec2:DescribeNatGateways, ec2:DescribeVpcEndpoints',
    );
    // an account never tested and without errors has no details row
    expect(document.querySelector('tr[data-account-details="111111111111"]')).toBeNull();
  });

  it('Expected IAM policy: fetched when opened, rendered with Copy (viewers too)', async () => {
    const policy = {
      Version: '2012-10-17',
      Statement: [
        { Effect: 'Allow', Action: ['ec2:DescribeVpcs', 'ec2:DescribeSubnets'], Resource: '*' },
      ],
    };
    const calls = mockAwsFetch(
      routes((m, url) => {
        if (m === 'GET' && url.startsWith('/api/auth/me'))
          return { status: 200, body: { user: { ...adminUser, role: 'viewer' } } };
        if (m === 'GET' && url === '/api/cloud/policy')
          return {
            status: 200,
            body: { actions: ['ec2:DescribeVpcs', 'ec2:DescribeSubnets'], policy },
          };
        return undefined;
      }),
    );
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    render(
      <Wrap auth>
        <AwsInventoryCard settings={settings()} />
      </Wrap>,
    );
    const panel = await screen.findByTestId('inv-policy');
    expect(panel.textContent).toContain('Expected IAM policy');
    expect(calls.some((c) => c.url === '/api/cloud/policy')).toBe(false);
    const d = panel as HTMLDetailsElement;
    d.open = true;
    fireEvent(d, new Event('toggle'));
    await waitFor(() =>
      expect(panel.querySelector('pre')?.textContent).toContain('ec2:DescribeVpcs'),
    );
    expect(JSON.parse(panel.querySelector('pre')!.textContent!)).toEqual(policy);
    fireEvent.click(within(panel).getByTestId('copy-inventory_policy'));
    expect(writeText).toHaveBeenCalledWith(JSON.stringify(policy, null, 2));
  });
});

describe('[help] AWS inventory card: the limits have their (i) help', () => {
  it('every limit and the tag keys', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap auth>
        <HelpOn>
          <AwsInventoryCard settings={settings()} />
        </HelpOn>
      </Wrap>,
    );
    const limits = await screen.findByTestId('inv-limits');
    // 7 limits + the tag keys
    expect(expectEveryFieldHasHelp(limits)).toEqual({ fields: 8, covered: 8 });
    // the placeholders come from INVENTORY_LIMITS / TAG_KEYS_MAX
    const text = (k: string) =>
      document.querySelector(`[data-help-text="help.awsInventory.${k}"]`)?.textContent ?? '';
    expect(text('cloud_inventory_interval_min')).toContain('Default 15, 5–1,440');
    expect(text('cloud_inventory_tag_keys')).toContain('at most 50');
  });
});
