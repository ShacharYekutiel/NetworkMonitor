// [idea-S9] Shared credential accounts (api.md "[idea-S9] Shared credential accounts"). Admin only.
// One login (username + write-only password) used by connection profiles of the kinds winrm, ldap,
// psrp and db (`credentials.account_id`). The password is never returned.
import { api } from './client';

export type AccountUse = { id: number; kind: 'winrm' | 'ldap' | 'psrp' | 'db'; name: string };

export type CredentialAccount = {
  id: number;
  name: string;
  description: string;
  username: string | null;
  password: null;
  password_set: boolean;
  credentials_unreadable: boolean;
  used_by: AccountUse[];
  created_at: string | null;
  updated_at: string | null;
};

export type CredentialAccountInput = {
  name: string;
  description?: string;
  username: string;
  password: string;
};

/** PATCH: a subset; the password omitted keeps it (it cannot be cleared). */
export type CredentialAccountPatch = Partial<CredentialAccountInput>;

export const ACCOUNT_KINDS = ['winrm', 'ldap', 'psrp', 'db'] as const;

export const qka = {
  all: ['credentialAccounts'] as const,
};

export const accountsApi = {
  list: () => api.get<{ items: CredentialAccount[]; total: number }>('/credential-accounts'),
  create: (body: CredentialAccountInput) =>
    api.post<CredentialAccount>('/credential-accounts', body),
  update: (id: number, body: CredentialAccountPatch) =>
    api.patch<CredentialAccount>(`/credential-accounts/${id}`, body),
  remove: (id: number) => api.del(`/credential-accounts/${id}`),
};
