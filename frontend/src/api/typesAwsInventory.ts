// [1.10] AWS inventory (feature `cloud_inventory`): the accounts read by the inventory and the
// refresh status (/api/cloud/*). Field names are exact. The ExternalId is write-only: responses
// carry `access.external_id_set`, never the value.
import type { AwsAccessMode, AwsIdentity, AwsTestStep } from './types';

export type CloudAccountAccess = {
  mode: AwsAccessMode;
  role_arn: string | null;
  external_id_set: boolean;
};

/** One region of an account's last refresh: AWS error codes per call, never messages. */
export type CloudRegionStatus = {
  last_refresh?: string | null;
  ok?: boolean;
  /** `"ec2:DescribeVpcs": "UnauthorizedOperation"` */
  errors?: Record<string, string>;
  /** resource kinds whose listing hit a limit */
  truncated?: string[];
  baseline?: string[];
  counts?: Record<string, number>;
  changes?: number;
  pages?: number;
  duration_ms?: number;
};

export type CloudAccountStatus = {
  /** account-level error code (account_mismatch, aws_connection_unconfigured, network, timeout, …) */
  error?: string | null;
  identity?: { account?: string | null } | null;
  last_refresh?: string | null;
  duration_ms?: number | null;
  regions?: Record<string, CloudRegionStatus>;
};

export type CloudAccount = {
  id: number;
  account_id: string;
  name: string;
  /** null = the default connection */
  connection_id: number | null;
  access: CloudAccountAccess;
  regions: string[];
  all_regions: boolean;
  enabled: boolean;
  device_id: number | null;
  status: CloudAccountStatus;
  last_test: CloudLastTest | null;
};

/** The stored result of the account's last Test (POST /api/cloud/test). */
export type CloudLastTest = {
  ok: boolean;
  at: string;
  by: string;
  error_code: string | null;
  account?: string | null;
  /** IAM actions the Test found missing (`ec2:DescribeNatGateways`, …) */
  missing?: string[];
};

export type CloudAccountAccessIn = {
  mode: AwsAccessMode;
  role_arn: string | null;
  /** omitted on PATCH = keep the stored one; null = clear */
  external_id?: string | null;
};

export type CloudAccountIn = {
  account_id?: string;
  name?: string;
  connection_id?: number | null;
  access?: CloudAccountAccessIn;
  regions?: string[];
  all_regions?: boolean;
  enabled?: boolean;
  device_id?: number | null;
};

/** POST /api/cloud/test: a saved account (`account_id` = row id) with optional unsaved changes,
 *  or an unsaved account (`account` only, full fields). */
export type CloudTestRequest = {
  account_id?: number;
  account?: CloudAccountIn;
};

export type CloudTestResult = {
  ok: boolean;
  steps: AwsTestStep[];
  /** chain warnings plus `missing:<action>` */
  warnings: string[];
  error: { code: string; message: string } | null;
  identity: AwsIdentity | null;
  hop_identity: AwsIdentity | null;
  regions: string[];
  missing: string[];
};

/** GET /api/cloud/policy: the IAM policy the inventory needs. */
export type CloudPolicy = { actions: string[]; policy: Record<string, unknown> };

export type CloudStatusAccount = {
  id: number;
  account_id: string;
  name: string;
  enabled: boolean;
  running: boolean;
  queued: boolean;
  last_refresh: string | null;
  next_refresh: string | null;
  status: CloudAccountStatus;
};

export type CloudInventoryStatus = {
  running: boolean;
  last_refresh: string | null;
  counts: Record<string, number>;
  accounts: CloudStatusAccount[];
};

// --- [1.10] the cloud map and the inventory reads (GET /api/cloud/graph, resources, changes)

/** The resource types the inventory stores (`type` filter of /api/cloud/resources). */
export const AWS_RESOURCE_TYPES = [
  'vpc',
  'subnet',
  'route_table',
  'igw',
  'egress_only_igw',
  'nat_gateway',
  'peering',
  'tgw',
  'tgw_attachment',
  'vpn_connection',
  'eni',
  'instance',
  'security_group',
  'network_acl',
] as const;
export type AwsResourceType = (typeof AWS_RESOURCE_TYPES)[number];

/** Node types of the structure graph (resource types plus the drawn-only ones). */
export const CLOUD_NODE_TYPES = [
  'account',
  'vpc',
  'subnet',
  'igw',
  'egress_only_igw',
  'nat_gateway',
  'peering',
  'tgw',
  'tgw_attachment',
  'eni',
  'instance',
  'internet',
  'external',
] as const;

export type CloudGraphNode = {
  /** `acct:<account>`, `vpc:<vpc-id>`, `subnet:<id>`, `internet`, `ext:<id>`, … */
  id: string;
  type: string;
  label: string;
  /** the AWS state as read (available, running, …); null for drawn-only nodes */
  state: string | null;
  /** the inventory row id (GET /api/cloud/resources/{id}); null for drawn-only nodes */
  resource_id: number | null;
  device_ids: number[];
  group: string | null;
  /** ENIs folded into a subnet of a VPC that is not expanded */
  count?: number | null;
  bytes?: number | null;
  drops?: number | null;
};

export type CloudGraphEdge = {
  id: string;
  source: string;
  target: string;
  kind: string;
  state: 'ok' | 'down' | null;
};

export type CloudGraph = {
  level: 'structure';
  nodes: CloudGraphNode[];
  edges: CloudGraphEdge[];
  /** `no_inventory` when nothing is stored for the filters */
  notes: string[];
  /** `<account>:<region>` whose last refresh could not read everything */
  stale_regions: string[];
};

export type CloudGraphQuery = {
  account_id?: string;
  region?: string;
  vpc_id?: string;
  /** VPC ids whose ENIs / instances are drawn */
  expand?: string[];
};

export type AwsResource = {
  id: number;
  account_id: string;
  region: string;
  type: string;
  resource_id: string;
  parent_id: string | null;
  vpc_id: string | null;
  name: string | null;
  cidrs: string[];
  state: string | null;
  data: Record<string, unknown>;
  first_seen: string;
  last_seen: string;
  deleted_at: string | null;
};

export type AwsResourceChangeKind = 'created' | 'updated' | 'deleted';
export const AWS_CHANGE_KINDS: AwsResourceChangeKind[] = ['created', 'updated', 'deleted'];

export type AwsResourceDetail = AwsResource & {
  children: AwsResource[];
  changes: { time: string; kind: AwsResourceChangeKind; change: unknown }[];
  flows: null;
};

export type CloudResourceQuery = {
  type?: string;
  account_id?: string;
  region?: string;
  vpc_id?: string;
  q?: string;
  include_deleted?: boolean;
  page?: number;
  page_size?: number;
};

export type CloudChange = {
  id: number;
  time: string;
  account_id: string;
  region: string;
  type: string;
  resource_id: string;
  vpc_id: string | null;
  name: string | null;
  kind: AwsResourceChangeKind;
  change: unknown;
};

export type CloudChangeQuery = {
  since?: string;
  type?: string;
  resource_id?: string;
  account_id?: string;
  kind?: AwsResourceChangeKind;
  cursor?: string;
  limit?: number;
};

export type CloudChangePage = { items: CloudChange[]; next_cursor: string | null };

/** [1.11 stage I, H12] a cloud machine / gateway linked to the device list (GET /api/cloud/devices) */
export type CloudDeviceLink = 'created' | 'joined' | 'pending';
export type CloudDevice = {
  id: number;
  provider: string;
  account_id: string;
  location: string;
  type: string;
  /** the device kind it maps to (`vm` for an instance, `router` for a gateway) */
  kind: string | null;
  resource_id: string;
  name: string | null;
  ips: string[];
  device_id: number | null;
  device_name: string | null;
  link: CloudDeviceLink;
  /** why a match waits for approval: one address only, or anything else (`ambiguous`: several
   * possible devices, or [1.11 cloud fixes] B a name-only match with its one candidate) */
  reason: 'ip_only' | 'ambiguous' | null;
  candidates: { id: number; name: string | null }[];
  gone: boolean;
  first_seen: string | null;
  last_seen: string | null;
  decided_by: string | null;
  decided_at: string | null;
};
/** [1.11 cloud fixes] D: a cloud resource linked to a device (GET /api/cloud/device-links/{id}) */
export type CloudDeviceLinkItem = {
  provider: string;
  account_id: string;
  account_name: string | null;
  location: string;
  type: string;
  resource_id: string;
  name: string | null;
  link: 'created' | 'joined';
  gone: boolean;
  first_seen: string | null;
  last_seen: string | null;
};
export type CloudDevicePage = {
  /** the setting `cloud_inventory_devices_enabled` */
  enabled: boolean;
  /** matches waiting for approval (all pages) */
  pending: number;
  items: CloudDevice[];
  total: number;
  page: number;
  page_size: number;
};
