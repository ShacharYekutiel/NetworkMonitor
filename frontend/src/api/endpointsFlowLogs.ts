// [1.10.0] VPC Flow Logs (docs/api.md "[1.10.0] Phase 4, part 2"). Paths and fields are exact.
// Configuration: /api/aws/flowlogs/* (admin, session only). Data: the existing /api/flows/*
// endpoints with `scope=cloud`, plus /api/flows/cloud/*.
import { api, buildUrl, type Query } from './client';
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
  Exposure,
  ExposureQuery,
  FlowInterface,
  FlowLogDiscoverRequest,
  FlowLogDiscoverResult,
  FlowLogPolicies,
  FlowLogSource,
  FlowLogSourceIn,
  FlowLogTestRequest,
  FlowLogTestResult,
  FilterField,
  FilterInfo,
  FlowRecordPage,
  FlowRecordsQuery,
  FlowRecordsStatus,
  FlowSuggest,
  RrQuery,
  RrSeries,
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
  filterCheck: (filter: string) => ['flows-cloud-filter', filter] as const,
  records: (q: object) => ['flows-cloud-records', q] as const,
  suggest: (q: object) => ['flows-cloud-suggest', q] as const,
  rr: (q: object) => ['flows-cloud-rr', q] as const,
  /** [1.10.0 search, exposure] */
  exposure: (q: object) => ['flows-cloud-exposure', q] as const,
};

// [1.11 stage I] `/api/cloud/traffic/*` (1.10 `/api/aws/flowlogs/*`)
const src = (id: number) => `/cloud/traffic/sources/${id}`;

export const endpointsFlowLogs = {
  sources: () => api.get<{ items: FlowLogSource[] }>('/cloud/traffic/sources').then((r) => r.items),
  source: (id: number) => api.get<FlowLogSource>(src(id)),
  createSource: (body: FlowLogSourceIn) => api.post<FlowLogSource>('/cloud/traffic/sources', body),
  updateSource: (id: number, body: FlowLogSourceIn) => api.patch<FlowLogSource>(src(id), body),
  deleteSource: (id: number) => api.del(src(id)),
  pollNow: (id: number) =>
    api.post<{ queued: boolean; reason?: 'running' | 'disabled' }>(`${src(id)}/poll`),
  test: (body: FlowLogTestRequest) =>
    api.post<FlowLogTestResult>('/cloud/test', { target: 'traffic_source', ...body }),
  /** POST: the ExternalId never travels in a URL */
  discover: (body: FlowLogDiscoverRequest) =>
    api.post<FlowLogDiscoverResult>('/cloud/traffic/discover', body),
  policies: (body: FlowLogTestRequest) =>
    api.post<FlowLogPolicies>('/cloud/policy', { for: 'traffic_source', ...body }),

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
  recordsStatus: () =>
    api.get<FlowRecordsStatus>('/flows/search/records/status', { source: 'cloud' }),

  // --- [1.10.0 search] search (viewer)
  /** parses and resolves names; `422 filter_invalid` with FilterError[] details */
  filterCheck: (filter: string) =>
    api.get<FilterInfo>('/flows/search/filter', { source: 'cloud', filter }),
  records: (q: FlowRecordsQuery) =>
    api.get<FlowRecordPage>('/flows/search/records', { source: 'cloud', ...q } as Query),
  suggest: (q: { field?: FilterField | 'any' | 'fields'; q?: string; limit?: number }) =>
    api.get<FlowSuggest>('/flows/search/suggest', { source: 'cloud', ...q } as Query),
  /** requests vs replies of a filter narrowed to one port or one conversation (`rr.eligible`) */
  rr: (q: RrQuery) => api.get<RrSeries>('/flows/cloud/rr', q as Query),
  /** the direct CSV download (same parameters as records, no order / limit / cursor) */
  recordsCsvUrl: (q: Omit<FlowRecordsQuery, 'order' | 'limit' | 'cursor'>) =>
    buildUrl('/flows/search/records.csv', { source: 'cloud', ...q } as Query),

  // --- [1.10.0 search, exposure] Internet exposure (viewer; setting flows_exposure_enabled)
  exposure: (q: ExposureQuery) => api.get<Exposure>('/flows/cloud/exposure', q as Query),
  /** the direct CSV download (same parameters) */
  exposureCsvUrl: (q: ExposureQuery) => buildUrl('/flows/cloud/exposure.csv', q as Query),
};
