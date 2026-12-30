// [4] Shared AWS connections (docs/api.md "[4] Shared AWS connections"). Paths and fields are exact.
import { api, buildUrl } from './client';
import { postForm } from './endpoints3b';
import type { CsrRequest, ReentryConfirmation } from './types3b';
import type {
  AwsCertInfo,
  AwsConnection,
  AwsConnectionInput,
  AwsCsrInfo,
  AwsPolicies,
  AwsTestRequest,
  AwsTestResult,
} from './types4';

export const qk4 = {
  connections: ['aws-connections'] as const,
  policies: (id: number, roleArn: string, externalId: string) =>
    ['aws-policies', id, roleArn, externalId] as const,
};

// [1.11 stage I] the shared cloud layer: `/api/cloud/connections*` (1.10 `/api/cloud/connections*`)
const base = (id: number) => `/cloud/connections/${id}`;

export const endpoints4 = {
  connections: () => api.get<AwsConnection[]>('/cloud/connections'),
  connection: (id: number) => api.get<AwsConnection>(base(id)),
  createConnection: (body: AwsConnectionInput) =>
    api.post<AwsConnection>('/cloud/connections', body),
  updateConnection: (id: number, body: AwsConnectionInput & { test_id?: string }) =>
    api.patch<AwsConnection>(base(id), body),
  deleteConnection: (id: number) => api.del(base(id)),
  /**
   * `test_id` is needed while an ON consumer uses the default implicitly (422 test_required,
   * reason `implicit_default`); `confirm` = the [1.10.0] re-entry confirmation (the new
   * default's stored secret / session token, compared by the server and never stored).
   */
  setDefault: (id: number, testId?: string | null, confirm?: ReentryConfirmation) => {
    const body = { ...(testId ? { test_id: testId } : {}), ...(confirm ?? {}) };
    return api.post<AwsConnection[]>(
      `${base(id)}/default`,
      Object.keys(body).length ? body : undefined,
    );
  },
  /** [1.11 stage I] the one stepped Test, target `connection` */
  test: (body: AwsTestRequest) =>
    api.post<AwsTestResult>('/cloud/test', { target: 'connection', ...body }),
  /** [1.10.0] POST: the ExternalId travels in the body, never in a URL */
  policies: (id: number, roleArn?: string | null, externalId?: string | null) =>
    api.post<AwsPolicies>('/cloud/policy', {
      for: 'connection',
      connection_id: id,
      role_arn: roleArn || null,
      external_id: externalId || null,
    }),
  uploadCert: (id: number, file: File, key: File | null, password: string) => {
    const fd = new FormData();
    fd.append('file', file);
    if (key) fd.append('key', key);
    if (password) fd.append('password', password);
    return postForm<AwsCertInfo>(`${base(id)}/cert`, fd);
  },
  deleteCert: (id: number) => api.del(`${base(id)}/cert`),
  createCsr: (id: number, body: CsrRequest) => api.post<AwsCsrInfo>(`${base(id)}/cert/csr`, body),
  csrDownloadUrl: (id: number) => buildUrl(`${base(id)}/cert/csr`),
  deleteCsr: (id: number) => api.del(`${base(id)}/cert/csr`),
  copyCert: (id: number, fromId: number) =>
    api.post<AwsConnection>(`${base(id)}/cert/copy`, { from_connection_id: fromId }),
  externalId: () => api.post<{ external_id: string }>('/cloud/external-id'),
};
