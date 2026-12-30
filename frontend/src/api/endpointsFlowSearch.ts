// [1.10.0 search, on-prem] The search API of either scope of the Flows page (docs/api.md
// "[1.10.0 search]" and "[1.10.0 search] On-prem flows"): the bar's filter check and suggestions
// by scope (the AWS scope's keys and paths unchanged), and the device scope's conversation rows,
// CSV and status.
import { api, buildUrl, type Query } from './client';
import { endpointsFlowLogs, qkFlowLogs } from './endpointsFlowLogs';
import type {
  DeviceFlowRecordPage,
  DeviceFlowRecordsQuery,
  DeviceSearchStatus,
  FilterField,
  FilterInfo,
  FlowSearchScope,
  FlowSuggest,
} from './types';

export type SuggestQuery = { field?: FilterField | 'any' | 'fields'; q?: string; limit?: number };

export const qkFlowSearch = {
  filterCheck: (scope: FlowSearchScope, filter: string) =>
    scope === 'cloud' ? qkFlowLogs.filterCheck(filter) : (['flows-device-filter', filter] as const),
  suggest: (scope: FlowSearchScope, q: object) =>
    scope === 'cloud' ? qkFlowLogs.suggest(q) : (['flows-device-suggest', q] as const),
  deviceRecords: (q: object) => ['flows-device-records', q] as const,
  deviceStatus: ['flows-device-search-status'] as const,
};

export const flowSearchApi = (scope: FlowSearchScope) =>
  scope === 'cloud'
    ? { filterCheck: endpointsFlowLogs.filterCheck, suggest: endpointsFlowLogs.suggest }
    : {
        filterCheck: (filter: string) =>
          api.get<FilterInfo>('/flows/search/filter', { source: 'device', filter }),
        suggest: (q: SuggestQuery) =>
          api.get<FlowSuggest>('/flows/search/suggest', { source: 'device', ...q } as Query),
      };

export const endpointsDeviceSearch = {
  records: (q: DeviceFlowRecordsQuery) =>
    api.get<DeviceFlowRecordPage>('/flows/search/records', { source: 'device', ...q } as Query),
  /** the direct CSV download (same parameters as records, no order / limit / cursor) */
  recordsCsvUrl: (q: Omit<DeviceFlowRecordsQuery, 'order' | 'limit' | 'cursor'>) =>
    buildUrl('/flows/search/records.csv', { source: 'device', ...q } as Query),
  status: () => api.get<DeviceSearchStatus>('/flows/search/records/status', { source: 'device' }),
};
