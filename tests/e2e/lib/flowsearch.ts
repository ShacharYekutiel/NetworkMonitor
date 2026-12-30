// [1.10.0 search] helpers of the Flow Logs search specs 120 (B: search) and 121 (C: requests vs replies)
// (docs/architecture.md § 15.2.25–15.2.31, api.md "[1.10.0 search]"). The AWS side is the shared mock of run.sh:
// the S3 flow-log stub (lib/flowlogs.ts) for the records and the EC2 inventory stub (lib/inventory.ts) for the
// names. Both specs use one inventory world of their own (below): instances web-1 / web-2 in subnet web-a,
// sql-node-2 in subnet db-b, and two instances both named "cache" (an ambiguous name). Flow-log records carry the
// inventory's account (the mock STS identity) and its VPC / subnet / ENI ids, so the record store resolves their
// names ("10.0.1.10 (web-1)") and `instance = web-1` selects the records captured at web-1's ENI.
import { expect, type Page } from '@playwright/test';
import { type Api } from './helpers';
import { raw } from './lab';
import { setFeatures } from './lab3';
import { OWNER, REGION, createTestedSource, deleteSources, ensureFlowConnection, flowMock, pollAndWait } from './flowlogs';
import {
  INV_ACCOUNT, INV_REGION, cloudAccounts, ensureInventoryConnection, invMock, nameTag, refreshAndWait,
} from './inventory';

/** The flow logs' account = the inventory account (the mock STS identity of the static key). */
export const S_ACCT = INV_ACCOUNT;
export const S_VPC = 'vpc-0ab1c2d3e4f501200';
export const S_SUB_WEB = 'subnet-0ab1c2d3e4f501201';
export const S_SUB_DB = 'subnet-0ab1c2d3e4f501202';
export const ENI_WEB1 = 'eni-0ab1c2d3e4f501211';
export const ENI_WEB2 = 'eni-0ab1c2d3e4f501212';
export const ENI_SQL = 'eni-0ab1c2d3e4f501213';
export const ENI_CACHE1 = 'eni-0ab1c2d3e4f501214';
export const ENI_CACHE2 = 'eni-0ab1c2d3e4f501215';
export const I_WEB1 = 'i-0ab1c2d3e4f501221';
export const I_WEB2 = 'i-0ab1c2d3e4f501222';
export const I_SQL = 'i-0ab1c2d3e4f501223';
export const I_CACHE1 = 'i-0ab1c2d3e4f501224';
export const I_CACHE2 = 'i-0ab1c2d3e4f501225';
export const IP = { web1: '10.0.1.10', web2: '10.0.1.20', sql: '10.0.2.40', cache1: '10.0.2.50', cache2: '10.0.2.51' };
const INV_NAME = 'QA search inventory (mock)';

function eni(id: string, subnet: string, ip: string, instance: string, name: string) {
  return {
    networkInterfaceId: id, subnetId: subnet, vpcId: S_VPC, availabilityZone: 'eu-west-1a',
    description: `${name} primary`, interfaceType: 'interface', requesterManaged: false, status: 'in-use',
    privateIpAddress: ip, privateIpAddressesSet: [{ privateIpAddress: ip, primary: true }],
    attachment: { instanceId: instance }, groupSet: [],
  };
}
function instance(id: string, subnet: string, ip: string, eniId: string, name: string) {
  return {
    instanceId: id, instanceType: 't3.small', instanceState: { name: 'running' }, subnetId: subnet, vpcId: S_VPC,
    privateIpAddress: ip, tagSet: nameTag(name), networkInterfaceSet: [{ networkInterfaceId: eniId }],
  };
}
/** The inventory world of the search specs (region INV_REGION = REGION). */
export function searchWorld(): Record<string, unknown[]> {
  return {
    vpc: [{
      vpcId: S_VPC, state: 'available', cidrBlock: '10.0.0.0/16',
      cidrBlockAssociationSet: [{ cidrBlock: '10.0.0.0/16', cidrBlockState: { state: 'associated' } }],
      isDefault: false, tagSet: nameTag('search-prod'),
    }],
    subnet: [
      { subnetId: S_SUB_WEB, vpcId: S_VPC, cidrBlock: '10.0.1.0/24', availabilityZone: 'eu-west-1a', state: 'available', tagSet: nameTag('web-a') },
      { subnetId: S_SUB_DB, vpcId: S_VPC, cidrBlock: '10.0.2.0/24', availabilityZone: 'eu-west-1b', state: 'available', tagSet: nameTag('db-b') },
    ],
    route_table: [], igw: [], egress_only_igw: [], nat_gateway: [], peering: [], tgw: [], tgw_attachment: [],
    eni: [
      eni(ENI_WEB1, S_SUB_WEB, IP.web1, I_WEB1, 'web-1'),
      eni(ENI_WEB2, S_SUB_WEB, IP.web2, I_WEB2, 'web-2'),
      eni(ENI_SQL, S_SUB_DB, IP.sql, I_SQL, 'sql-node-2'),
      eni(ENI_CACHE1, S_SUB_DB, IP.cache1, I_CACHE1, 'cache'),
      eni(ENI_CACHE2, S_SUB_DB, IP.cache2, I_CACHE2, 'cache'),
    ],
    instance: [
      instance(I_WEB1, S_SUB_WEB, IP.web1, ENI_WEB1, 'web-1'),
      instance(I_WEB2, S_SUB_WEB, IP.web2, ENI_WEB2, 'web-2'),
      instance(I_SQL, S_SUB_DB, IP.sql, ENI_SQL, 'sql-node-2'),
      instance(I_CACHE1, S_SUB_DB, IP.cache1, ENI_CACHE1, 'cache'),
      instance(I_CACHE2, S_SUB_DB, IP.cache2, ENI_CACHE2, 'cache'),
    ],
    security_group: [], sg_rule: [], network_acl: [],
  };
}

/** cloud_inventory ON, the search world in the stub, the inventory account (created once), refreshed. */
export async function ensureSearchInventory(admin: Api): Promise<void> {
  await setFeatures(admin, { cloud_inventory: true });
  const conn = await ensureInventoryConnection(admin);
  await invMock({ world: { [INV_REGION]: searchWorld() } });
  if (!(await cloudAccounts(admin)).some((a) => a.account_id === INV_ACCOUNT)) {
    const r = await raw(admin, 'POST', '/api/cloud/accounts', {
      account_id: INV_ACCOUNT, name: INV_NAME, connection_id: conn.id, regions: [INV_REGION],
    });
    expect(r.status, r.text).toBe(201);
  }
  await refreshAndWait(admin);
  const eniRow = await admin.get(`/api/cloud/resources?type=eni&account_id=${INV_ACCOUNT}&q=${ENI_WEB1}&page_size=10`);
  expect((eniRow.items as any[]).map((x) => x.resource_id), 'web-1 ENI in the inventory').toContain(ENI_WEB1);
}

/** A custom-v5 record of the search world (account S_ACCT). */
export type SRec = {
  subnet: string; eni: string; src: string; dst: string; sport: number; dport: number; nbytes: number;
  start: number; end: number; direction: 'ingress' | 'egress'; action?: 'ACCEPT' | 'REJECT';
};
const INSTANCE_OF_ENI: Record<string, string> = {
  [ENI_WEB1]: I_WEB1, [ENI_WEB2]: I_WEB2, [ENI_SQL]: I_SQL, [ENI_CACHE1]: I_CACHE1, [ENI_CACHE2]: I_CACHE2,
};
/** A CUSTOM_V5 line (tests/sim/aws/flowlogs/build.py `v5x` field order): TCP, 1 packet, the ENI's instance. */
export function v5Line(r: SRec): string {
  const inst = INSTANCE_OF_ENI[r.eni] ?? '-';
  return [5, S_VPC, r.subnet, inst, r.eni, S_ACCT, 'IPv4', r.src, r.dst, r.sport, r.dport, r.src, r.dst, 6, r.nbytes, 1,
    r.start, r.end, r.action ?? 'ACCEPT', '-', 'OK', r.direction, 1].join(' ');
}
/** One gzip v5 object of `records` in `bucket` / `prefix` (plain layout, key time `t`). */
export function sObject(bucket: string, prefix: string, fl: string, t: number, records: SRec[]) {
  return {
    bucket,
    key: { prefix, account: S_ACCT, region: REGION, fl, t },
    header: 'v5',
    records: [],
    lines: records.map(v5Line),
  };
}

/**
 * A source of the search world that stores records from its first poll: the bucket (cleared), the objects /
 * scenarios delivered, the source created with `raw_store: true` after a Test, polled. Returns the source and
 * the mock's answer (scenario expectations).
 */
export async function searchSource(
  admin: Api, api: Api, o: { name: string; bucket: string; prefix: string; objects?: unknown[]; scenarios?: unknown[] },
): Promise<{ source: any; mock: any }> {
  await setFeatures(admin, { cloud_traffic: true });
  await deleteSources(admin, [o.name]);
  const conn = await ensureFlowConnection(admin);
  const mock = await flowMock({
    buckets: { [o.bucket]: { owner: OWNER, region: REGION, principals: null, clear: true } },
    objects: o.objects ?? [],
    scenarios: o.scenarios ?? [],
  });
  const { source } = await createTestedSource(api, {
    name: o.name, destination: 's3', connection_id: conn.id, region: REGION, bucket: o.bucket, bucket_owner: OWNER,
    prefix: o.prefix, layout: 'auto', hourly: null, raw_store: true,
  });
  expect(source.raw_store).toBe(true);
  await pollAndWait(api, source.id);
  return { source, mock };
}

/** Every request of the page to the search / record-store endpoints (exact paths), from now on. */
export const SEARCH_PATHS = [
  '/api/flows/search/filter?source=cloud', '/api/flows/search/suggest?source=cloud', '/api/flows/search/records?source=cloud', '/api/flows/search/records.csv?source=cloud',
  '/api/flows/search/records/status?source=cloud', '/api/flows/cloud/rr',
];
/**
 * [1.11 stage I] The key a request is watched by: its path, plus `?source=…` on the one search
 * (`/api/flows/search/*?source=device|cloud`; 1.10 had a path per source).
 */
export function searchKey(url: string): string {
  const u = new URL(url);
  const src = u.pathname.startsWith('/api/flows/search/') ? u.searchParams.get('source') : null;
  return src ? `${u.pathname}?source=${src}` : u.pathname;
}
export function searchRequests(page: Page, paths: readonly string[] = SEARCH_PATHS): string[] {
  const seen: string[] = [];
  page.on('request', (r) => {
    const p = searchKey(r.url());
    if (paths.includes(p)) seen.push(`${r.method()} ${p}`);
  });
  return seen;
}
/** `/flows?q=…&range=…` (the page URL a link carries). */
export function flowsUrl(q: string, range = '1h', extra: Record<string, string> = {}): string {
  const p = new URLSearchParams();
  if (q) p.set('q', q);
  if (range !== '1h') p.set('range', range);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  const s = p.toString();
  return `/flows${s ? `?${s}` : ''}`;
}
/** The URL's `q` (decoded). */
export const urlQ = (page: Page) => new URL(page.url()).searchParams.get('q');
/** The record rows of the records table. */
export const recordRows = (page: Page) => page.getByTestId('flow-records').locator('tr[data-record]');
