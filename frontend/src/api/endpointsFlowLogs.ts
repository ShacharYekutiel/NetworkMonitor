// [1.10.0] VPC Flow Logs (docs/api.md "[1.10.0] Phase 4, part 2"). Paths and fields are exact.
// Configuration: /api/aws/flowlogs/* (admin, session only). Data: the existing /api/flows/*
// endpoints with `scope=cloud`, plus /api/flows/cloud/*.
import { api, type Query } from './client';
import type {
  CloudBreakdown,
  CloudBreakdownBy,
  CloudEntities,
  CloudEntityKind,
  CloudFlowQuery,
  CloudFlowStatus,
  CloudGroup,
  CloudSeries,
  CloudTop,
  FlowInterface,
  FlowLogDiscoverRequest,
  FlowLogDiscoverResult,
  FlowLogPolicies,
  FlowLogSource,
  FlowLogSourceIn,
  FlowLogTestRequest,
  FlowLogTestResult,
  FlowRecordsStatus,
} from './types';

export const qkFlowLogs = {
  sources: ['aws-flowlog-sources'] as const,
  policies: (body: FlowLogTestRequest) => ['aws-flowlog-policies', body] as const,
  cloudStatus: (q: object) => ['flows-cloud-status', q] as const,
  cloudEntities: (q: object) => ['flows-cloud-entities', q] as const,
  cloudBreakdown: (q: object) => ['flows-cloud-breakdown', q] as const,
  cloudTop: (kind: string, q: object) => ['flows-cloud-top', kind, q] as const,
  cloudSeries: (q: object) => ['flows-cloud-series', q] as const,
  cloudInterfaces: (q: object) => ['flows-cloud-interfaces', q] as const,
  /** [1.10.0 search] */
  recordsStatus: ['flows-cloud-records-status'] as const,
};

const src = (id: number) => `/aws/flowlogs/sources/${id}`;

export const endpointsFlowLogs = {
  sources: () => api.get<{ items: FlowLogSource[] }>('/aws/flowlogs/sources').then((r) => r.items),
  source: (id: number) => api.get<FlowLogSource>(src(id)),
  createSource: (body: FlowLogSourceIn) => api.post<FlowLogSource>('/aws/flowlogs/sources', body),
  updateSource: (id: number, body: FlowLogSourceIn) => api.patch<FlowLogSource>(src(id), body),
  deleteSource: (id: number) => api.del(src(id)),
  pollNow: (id: number) =>
    api.post<{ queued: boolean; reason?: 'running' | 'disabled' }>(`${src(id)}/poll`),
  test: (body: FlowLogTestRequest) => api.post<FlowLogTestResult>('/aws/flowlogs/test', body),
  /** POST: the ExternalId never travels in a URL */
  discover: (body: FlowLogDiscoverRequest) =>
    api.post<FlowLogDiscoverResult>('/aws/flowlogs/discover', body),
  policies: (body: FlowLogTestRequest) => api.post<FlowLogPolicies>('/aws/flowlogs/policies', body),

  // --- data (viewer): the existing flows endpoints with scope=cloud
  topTalkers: (q: CloudFlowQuery & { side?: 'src' | 'dst' | 'both'; group?: CloudGroup }) =>
    api.get<CloudTop>('/flows/top/talkers', q as Query),
  topApplications: (q: CloudFlowQuery) => api.get<CloudTop>('/flows/top/applications', q as Query),
  topConversations: (q: CloudFlowQuery) =>
    api.get<CloudTop>('/flows/top/conversations', q as Query),
  series: (q: CloudFlowQuery & { split?: 'none' | 'app' | 'host' }) =>
    api.get<CloudSeries>('/flows/series', q as Query),
  interfaces: (q: CloudFlowQuery) =>
    api.get<{ items: FlowInterface[] }>('/flows/interfaces', q as Query),
  cloudStatus: (q: { since?: string; until?: string }) =>
    api.get<CloudFlowStatus>('/flows/cloud/status', q as Query),
  cloudEntities: (q: {
    kind: CloudEntityKind;
    account_id?: string;
    region?: string;
    vpc_id?: string;
    subnet_id?: string;
    q?: string;
    limit?: number;
  }) => api.get<CloudEntities>('/flows/cloud/entities', q as Query),
  cloudBreakdown: (q: Omit<CloudFlowQuery, 'scope'> & { by: CloudBreakdownBy }) =>
    api.get<CloudBreakdown>('/flows/cloud/breakdown', q as Query),

  // --- [1.10.0 search] record store
  recordsStatus: () => api.get<FlowRecordsStatus>('/flows/cloud/records/status'),
};
