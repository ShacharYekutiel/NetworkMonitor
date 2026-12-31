// [1.10] helpers of the AWS inventory spec i60 (feature `cloud_inventory`; api.md § [4] "Cloud inventory").
// The AWS side is the shared Bedrock mock started by run.sh ($BEDROCK_URL): the mock STS (GetCallerIdentity of the
// static access key → account 111122223333) and the EC2 Describe* stub tests/sim/aws/mock_ec2_inventory.py
// (answers the inventory's 15 actions; every other EC2 action is recorded `forbidden`), driven over HTTP through
// `$BEDROCK_URL/_inventory`. NetworkMonitor reaches the stub only through the connection's endpoint overrides
// (sts / ec2 → the mock), i.e. through the read-only transport with the inventory's operation allowlist.
import { expect } from '@playwright/test';
import { type Api } from './helpers';
import { raw } from './lab';
import { AK, BEDROCK_URL, MOCK_ENDPOINT, SK } from './lab3b';

export const INV_REGION = 'eu-west-1';
/** The account the mock STS reports for the static access key (tests/sim/aws/mock_sts.py STATIC_USER). */
export const INV_ACCOUNT = '111122223333';
export const INV_CONN = 'QA inventory (mock)';
/** The connection's own region: the Test's DescribeRegions goes there. */
export const INV_CONN_REGION = 'us-east-1';

// ------------------------------------------------------------------------------------------------ mock control
export async function invMock(body?: Record<string, unknown>, since = 0): Promise<{ config: any; requests: any[] }> {
  const r = await fetch(`${BEDROCK_URL}/_inventory${since ? `?since=${since}` : ''}`, {
    method: body ? 'POST' : 'GET',
    body: body ? JSON.stringify(body) : undefined,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
  });
  const t = await r.text();
  if (!r.ok) throw new Error(`/_inventory -> ${r.status} ${t}`);
  return JSON.parse(t);
}
/** The stub's world of INV_REGION (a copy to mutate and send back with `patch`). */
export async function invWorld(): Promise<Record<string, any[]>> {
  return (await invMock()).config.regions[INV_REGION];
}
export const nameTag = (v: string) => [{ key: 'Name', value: v }];

/** Every request the mock recorded after `since` (all services). */
export async function mockLog(since = 0): Promise<any[]> {
  const r = await fetch(`${BEDROCK_URL}/_requests?since=${since}`);
  expect(r.status).toBe(200);
  return r.json();
}
export async function mockSeq(): Promise<number> {
  const all = await mockLog();
  return all.length ? all[all.length - 1].seq : 0;
}
/**
 * The inventory's read-only rule as the stubs see it (after `since`): only STS GetCallerIdentity and the
 * inventory's EC2 Describe* / DescribeRegions arrived, nothing `forbidden`, and every one was SigV4-verified
 * (the mock verifies signatures: `/_config` verify_signatures is never turned off by this spec).
 */
export async function expectInventoryTrafficOnly(since: number): Promise<{ ec2: number; sts: number; actions: string[] }> {
  const all = await mockLog(since);
  expect(all.filter((e) => e.forbidden), 'forbidden requests recorded by the AWS stubs').toEqual([]);
  const ops = [...new Set(all.map((e) => String(e.op)))].sort();
  expect(ops.every((o) => o === 'ec2_inventory' || o === 'sts_get_caller_identity'), `ops seen: ${ops.join(', ')}`).toBe(true);
  const badSig = all.filter((e) => !e.sig?.ok).map((e) => ({ op: e.op, action: e.action, sig: e.sig }));
  expect(badSig, 'requests without a verified SigV4 signature').toEqual([]);
  const actions = [...new Set(all.filter((e) => e.op === 'ec2_inventory').map((e) => String(e.action)))].sort();
  for (const a of actions) expect(a, 'only Describe* calls').toMatch(/^Describe[A-Za-z]+$/);
  return {
    ec2: all.filter((e) => e.op === 'ec2_inventory').length,
    sts: all.filter((e) => e.op === 'sts_get_caller_identity').length,
    actions,
  };
}

// ------------------------------------------------------------------------------------------------ NetworkMonitor
/** STS (us-east-1) and EC2 (the connection's region for DescribeRegions, INV_REGION for the reads) → the mock. */
export function inventoryOverrides(): Record<string, string>[] {
  return [
    { service: 'sts', region: INV_CONN_REGION, url: MOCK_ENDPOINT },
    { service: 'ec2', region: INV_CONN_REGION, url: MOCK_ENDPOINT },
    { service: 'ec2', region: INV_REGION, url: MOCK_ENDPOINT },
  ];
}
/** The access-key connection of i60 (created once; its overrides refreshed). */
export async function ensureInventoryConnection(api: Api): Promise<any> {
  const list: any[] = await api.get('/api/cloud/connections');
  const cur = list.find((c) => c.name === INV_CONN);
  const fields = {
    auth_mode: 'access_key', region: INV_CONN_REGION, proxy_mode: 'direct', endpoint_overrides: inventoryOverrides(),
    access_key_id: AK, secret_access_key: SK,
  };
  if (!cur) {
    const r = await raw(api, 'POST', '/api/cloud/connections', { name: INV_CONN, ...fields });
    expect(r.status, `create the inventory connection: ${r.text}`).toBe(201);
    return r.body;
  }
  const r = await raw(api, 'PATCH', `/api/cloud/connections/${cur.id}`, { endpoint_overrides: inventoryOverrides() });
  expect(r.status, `update the inventory connection: ${r.text}`).toBe(200);
  return r.body;
}
export async function deleteInventoryConnection(api: Api): Promise<void> {
  const c = ((await api.get('/api/cloud/connections')) as any[]).find((x) => x.name === INV_CONN);
  if (c) await raw(api, 'DELETE', `/api/cloud/connections/${c.id}`);
}

export async function cloudAccounts(api: Api): Promise<any[]> {
  return api.get('/api/cloud/accounts');
}
/** Deletes the inventory account `accountId` if listed (the feature must be ON). */
export async function deleteCloudAccount(api: Api, accountId = INV_ACCOUNT): Promise<void> {
  for (const a of await cloudAccounts(api))
    if (a.account_id === accountId) expect((await raw(api, 'DELETE', `/api/cloud/accounts/${a.id}`)).status).toBe(204);
}

/** The account's row of GET /api/cloud/status. */
export async function accountStatus(api: Api, accountId = INV_ACCOUNT): Promise<any> {
  const s = await api.get('/api/cloud/status');
  return (s.accounts as any[]).find((a) => a.account_id === accountId);
}
/**
 * Wait until the account has been refreshed (`last_refresh` set and different from `before`) and nothing of it is
 * running or queued. The collector picks a "refresh now" up at its next tick (≤ 30 s).
 */
export async function waitRefreshed(api: Api, before: string | null, accountId = INV_ACCOUNT, timeout = 90_000): Promise<any> {
  let a: any = null;
  await expect
    .poll(async () => {
      a = await accountStatus(api, accountId);
      if (!a) return 'no account';
      if (a.running || a.queued) return 'busy';
      return a.last_refresh && a.last_refresh !== before ? 'done' : `last_refresh ${a.last_refresh}`;
    }, { timeout, intervals: [500, 1000, 2000], message: `inventory refresh of ${accountId}` })
    .toBe('done');
  return a;
}
/** "Refresh now" through the API, then wait for that refresh (a refresh already running is waited for first). */
export async function refreshAndWait(api: Api, accountId = INV_ACCOUNT): Promise<any> {
  await expect
    .poll(async () => {
      const a = await accountStatus(api, accountId);
      return !!a && !a.running && !a.queued;
    }, { timeout: 90_000, intervals: [500, 1000], message: 'no refresh running before refresh now' })
    .toBe(true);
  const before = (await accountStatus(api, accountId)).last_refresh ?? null;
  // [1.11 cloud fixes] the collector now runs a request at once: wait until the clock is past the
  // previous refresh's second (last_refresh has whole seconds), so this one can never look the same
  if (before) {
    const after = Date.parse(before) + 1100;
    while (Date.now() < after) await new Promise((res) => setTimeout(res, 100));
  }
  const r = await raw(api, 'POST', '/api/cloud/refresh', { account_id: accountId });
  expect(r.status, r.text).toBe(202);
  expect(r.body.started).toBe(true);
  return waitRefreshed(api, before, accountId);
}

/** A resource row by type and id (live rows only unless `deleted`). */
export async function resourceOf(api: Api, type: string, id: string, deleted = false): Promise<any | undefined> {
  const r = await api.get(
    `/api/cloud/resources?type=${type}&account_id=${INV_ACCOUNT}&q=${encodeURIComponent(id)}&page_size=100${deleted ? '&include_deleted=true' : ''}`,
  );
  return (r.items as any[]).find((x) => x.resource_id === id);
}
/** The newest change record id so far (0 = none): change records outlive the account (retention). */
export async function lastChangeId(api: Api): Promise<number> {
  const r = await api.get('/api/cloud/changes?limit=1');
  return r.items.length ? r.items[0].id : 0;
}
/** Change records of `resource_id` newer than `after`. */
export async function changesOf(api: Api, resourceId: string, after: number): Promise<any[]> {
  const r = await api.get(`/api/cloud/changes?resource_id=${encodeURIComponent(resourceId)}&account_id=${INV_ACCOUNT}&limit=100`);
  return (r.items as any[]).filter((c) => c.id > after);
}
