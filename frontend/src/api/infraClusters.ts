// [infra-S4] Windows Server Failover Clustering: the types and endpoints of the cluster line
// (docs/api.md § [infra-S4], data-model § [infra-S4], architecture § IT.9). Paths and fields as the
// contract; nothing invented. Every endpoint needs the `infra_servers` feature (OFF → 409
// feature_disabled): callers only ask while it is ON. No secret anywhere (the cluster has no
// credential of its own; nodes use theirs).
import { api } from './client';
import type { L10n } from './dashboards';
import type { Binding, CollectionState } from './infra';
import type { SetCap } from './infraStorage';
import type { PrivilegeReport } from './infraVsphere';

/** The template whose bind dialog has the `cluster` block (architecture § IT.9.6). */
export const CLUSTER_TEMPLATE = 'windows_failover_cluster';
export const CLUSTER_NODE_TEMPLATE = 'windows_server';
export const CLUSTER_TEMPLATES_MAX = 10;

export type ClusterNodeState = 'up' | 'down' | 'paused' | 'joining' | 'unknown';
export type ClusterNodeAction = 'link' | 'create' | 'skip';
export type ClusterNodeItem = {
  name: string;
  state: ClusterNodeState;
  /** already a member device of this cluster */
  device_id: number | null;
  /** unique match only */
  match: { device_id: number; device_name: string; by: 'dns' | 'name' | 'address' } | null;
  ambiguous: boolean;
  proposed: ClusterNodeAction | 'existing';
  /** can serve the cluster's queries now (null in a dry run) */
  collecting: boolean | null;
  privilege_state: PrivilegeReport['state'] | null;
  os_version: string | null;
};
export type ClusterPreview = {
  about: {
    name: string;
    fqdn: string | null;
    functional_level: number | null;
    quorum_type: string | null;
    os_version: string;
    node_count: number;
  } | null;
  /** S3 reasons + "not_cluster_node" */
  about_error: { step: string; reason: string | null; message_l10n: L10n } | null;
  seed_device_id: number;
  nodes: ClusterNodeItem[];
  counts: Record<
    string,
    { rows: number; with_sensor: number; capped: boolean; cap: SetCap | null }
  >;
};
/** The cluster device's collection state carries the node that served (cluster devices only). */
export type ClusterCollectionState = CollectionState & {
  via_device_id?: number | null;
  via_device_name?: string | null;
};
export type ClusterSource = {
  binding_id: number;
  device_id: number;
  device_name: string;
  cluster: {
    name: string | null;
    fqdn: string | null;
    functional_level: number | null;
    quorum_type: string | null;
  };
  version_status: Binding['version_status'];
  support: Binding['support'];
  nodes: ClusterNodeItem[];
  node_order: number[];
  collection_device: { id: number; name: string } | null;
  node_failures: { device_id: number; at: string; step: string; class: string }[];
  new_nodes: number;
  evicted_with_device: number;
  stale: boolean;
  collection: ClusterCollectionState | null;
};
/** The node choice of the bind body and of a later confirm. */
export type ClusterNodesChoice = {
  group_id: number;
  templates?: string[];
  overrides?: Record<string, ClusterNodeAction>;
};
/** The `cluster` key of the bind body (required for `windows_failover_cluster`). */
export type ClusterBindBody = { seed_device_id: number; nodes?: ClusterNodesChoice | null };

export const qkClusters = {
  all: ['infra', 'clusters'] as const,
  list: ['infra', 'clusters', 'list'] as const,
  one: (b: number) => ['infra', 'clusters', 'one', b] as const,
  nodesPreview: (b: number) => ['infra', 'clusters', 'nodes', b] as const,
};
const cl = (b: number) => `/infra/clusters/${b}`;
export const clustersApi = {
  list: () => api.get<{ items: ClusterSource[] }>('/infra/clusters'),
  one: (b: number) => api.get<ClusterSource>(cl(b)),
  nodesPreview: (b: number) => api.get<{ items: ClusterNodeItem[] }>(`${cl(b)}/nodes/preview`),
  confirm: (b: number, body: ClusterNodesChoice) =>
    api.post<{ created: number; linked: number; skipped: number; source: ClusterSource }>(
      `${cl(b)}/nodes/confirm`,
      body,
    ),
  unlink: (b: number, deviceId: number) =>
    api.post<ClusterSource>(`${cl(b)}/nodes/${deviceId}/unlink`),
  nodeOrder: (b: number, deviceIds: number[]) =>
    api.put<ClusterSource>(`${cl(b)}/node-order`, { device_ids: deviceIds }),
};
