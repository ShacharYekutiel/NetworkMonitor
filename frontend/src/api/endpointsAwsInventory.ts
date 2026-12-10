// [1.10] AWS inventory (docs/api.md, /api/cloud/*): every route answers 409 feature_disabled while
// `aws_inventory` is OFF, so nothing here is called unless the feature is ON. Reads for any
// signed-in user, writes admin only.
import { api } from './client';
import type { CloudAccount, CloudAccountIn, CloudInventoryStatus } from './typesAwsInventory';

export const qkAwsInventory = {
  accounts: ['cloud-accounts'] as const,
  status: ['cloud-status'] as const,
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
  status: () => api.get<CloudInventoryStatus>('/cloud/status'),
};
