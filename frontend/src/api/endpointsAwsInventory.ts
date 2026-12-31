// [1.10] AWS inventory (docs/api.md, /api/cloud/*): every route answers 409 feature_disabled while
// `cloud_inventory` is OFF, so nothing here is called unless the feature is ON. Reads for any
// signed-in user, writes admin only.
import { api } from './client';
import type { Page } from './types';
import type {
  AwsResource,
  AwsResourceDetail,
  CloudAccount,
  CloudAccountIn,
  CloudChangePage,
  CloudChangeQuery,
  CloudDevice,
  CloudDeviceLink,
  CloudDeviceLinkItem,
  CloudDevicePage,
  CloudGraph,
  CloudGraphQuery,
  CloudInventoryStatus,
  CloudPolicy,
  CloudResourceQuery,
  CloudTestRequest,
  CloudTestResult,
} from './typesAwsInventory';

export const qkAwsInventory = {
  accounts: ['cloud-accounts'] as const,
  status: ['cloud-status'] as const,
  graph: (q: CloudGraphQuery) => ['cloud-graph', q] as const,
  resources: (q: CloudResourceQuery) => ['cloud-resources', q] as const,
  resource: (id: number) => ['cloud-resource', id] as const,
  changes: (q: CloudChangeQuery) => ['cloud-changes', q] as const,
  policy: ['cloud-policy'] as const,
  devices: (q: object) => ['cloud-devices', q] as const,
  deviceLinks: (deviceId: number) => ['cloud-devices', 'links', deviceId] as const,
};

const acc = (id: number) => `/cloud/accounts/${id}`;

export const endpointsAwsInventory = {
  accounts: () => api.get<CloudAccount[]>('/cloud/accounts'),
  account: (id: number) => api.get<CloudAccount>(acc(id)),
  createAccount: (body: CloudAccountIn) => api.post<CloudAccount>('/cloud/accounts', body),
  updateAccount: (id: number, body: CloudAccountIn) => api.patch<CloudAccount>(acc(id), body),
  deleteAccount: (id: number) => api.del(acc(id)),
  /** no account = every enabled account (body `{}`) */
  refresh: (accountId?: string) =>
    api.post<{ started: boolean }>('/cloud/refresh', accountId ? { account_id: accountId } : {}),
  /** Test a saved account (with unsaved changes) or an unsaved one; 429 rate_limited (admin) */
  test: (body: CloudTestRequest) => api.post<CloudTestResult>('/cloud/test', body),
  /** the IAM policy the inventory needs (viewers too) */
  policy: () => api.get<CloudPolicy>('/cloud/policy'),
  status: () => api.get<CloudInventoryStatus>('/cloud/status'),
  /** [1.11 stage I, H12] the cloud machines / gateways in the device list (admin) */
  devices: (q: { link?: CloudDeviceLink; page?: number; page_size?: number }) =>
    api.get<CloudDevicePage>('/cloud/devices', q),
  /** [1.11 cloud fixes] D: the cloud resources linked to one device (any signed-in user) */
  deviceLinks: (deviceId: number) =>
    api.get<{ items: CloudDeviceLinkItem[] }>(`/cloud/device-links/${deviceId}`),
  /** join a match waiting for approval to one of its candidate devices */
  approveDevice: (id: number, deviceId: number) =>
    api.post<CloudDevice>(`/cloud/devices/${id}/approve`, { device_id: deviceId }),
  /** not the same machine: the cloud resource gets a device of its own */
  rejectDevice: (id: number) => api.post<CloudDevice>(`/cloud/devices/${id}/reject`),
  /** the structure level of the cloud map; `expand` repeats (one per VPC) */
  graph: (q: CloudGraphQuery) =>
    api.get<CloudGraph>('/cloud/graph', {
      level: 'structure',
      account_id: q.account_id,
      region: q.region,
      vpc_id: q.vpc_id,
      expand: q.expand ?? [],
    }),
  resources: (q: CloudResourceQuery) =>
    api.get<Page<AwsResource>>('/cloud/resources', {
      ...q,
      include_deleted: q.include_deleted ? true : undefined,
    }),
  resource: (id: number) => api.get<AwsResourceDetail>(`/cloud/resources/${id}`),
  changes: (q: CloudChangeQuery) => api.get<CloudChangePage>('/cloud/changes', q),
};
