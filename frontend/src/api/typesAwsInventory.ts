// [1.10] AWS inventory (feature `aws_inventory`): the accounts read by the inventory and the
// refresh status (/api/cloud/*). Field names are exact. The ExternalId is write-only: responses
// carry `access.external_id_set`, never the value.
import type { AwsAccessMode } from './types';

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
  last_test: Record<string, unknown> | null;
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
