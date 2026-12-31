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
  /** [1.11 H7] a parent: the templates of its tree with tables (synced with it) */
  includes?: string[];
  /** [1.11 H7] a child: the template that includes it, and whether it still does */
  included_by?: string;
  included?: boolean;
  /** [1.11 H7] its link is paused (never synced while paused) */
  paused?: boolean;
};
/** [1.11 H7] what a parent's sync does to its child links */
export type IncludeChange = { template_id: string; link_id: number; sensors?: number[] };
export type IncludeChanges = {
  removed: IncludeChange[];
  back: IncludeChange[];
  new: { template_id: string }[];
  moved: IncludeChange[];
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
  /** [1.11 H7] a parent: the preview of each included template with tables */
  includes?: (SyncPreview & { error?: string })[];
  include_changes?: IncludeChanges;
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
