// [idea-S5] Keep a device template in sync (api.md "[idea-S5] Keep a device template in sync").
// Admin only; nothing changes until sync is turned on for a (device, template) from a preview.
import { api } from './client';

export type SyncSensorRef = { sensor_id: number; name: string };
export type SyncRow = { name: string; key: unknown[] };
export type TemplateSyncItem = {
  template_id: string;
  name: string;
  syncable: boolean;
  enabled: boolean;
  last_sync_at: string | null;
  last_result: {
    at?: string;
    added?: number;
    missing?: number;
    back?: number;
    capped?: number;
    present?: number;
    failed_entries?: string[]; // walked columns (walk OIDs)
    error?: string;
    /** [1.10 fix] sensors whose row moved that could not follow it (another sensor keeps it) */
    stuck?: number;
  } | null;
  ignored: number;
  new: SyncSensorRef[];
  missing: SyncSensorRef[];
};
export type SyncPreview = {
  device_id: number;
  template_id: string;
  present: number;
  new: SyncRow[];
  capped: SyncRow[];
  missing: SyncSensorRef[];
  back: SyncSensorRef[];
  failed_entries: string[]; // walked columns (walk OIDs)
  partial_entries: string[]; // walked columns (walk OIDs)
  truncated_tables: string[];
};

export const qkts = { list: (deviceId: number) => ['template-sync', deviceId] as const };
const base = (d: number) => `/devices/${d}/template-sync`;
export const templateSyncApi = {
  list: (d: number) => api.get<{ items: TemplateSyncItem[] }>(base(d)),
  preview: (d: number, t: string) =>
    api.post<SyncPreview>(`${base(d)}/${encodeURIComponent(t)}/preview`),
  set: (d: number, t: string, body: { enabled: boolean; ignored?: unknown[][] }) =>
    api.put<{ template_id: string; enabled: boolean }>(`${base(d)}/${encodeURIComponent(t)}`, body),
  run: (d: number, t: string) => api.post(`${base(d)}/${encodeURIComponent(t)}/run`),
  acknowledge: (d: number, t: string) =>
    api.post<{ acknowledged: number }>(`${base(d)}/${encodeURIComponent(t)}/acknowledge`),
};
