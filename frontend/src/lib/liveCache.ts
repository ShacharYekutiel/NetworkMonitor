import { notifyManager } from '@tanstack/react-query';
import type { Query, QueryClient, QueryFilters, QueryKey } from '@tanstack/react-query';
import { qk } from '../api/endpoints';
import { qk3 } from '../api/endpoints3';
import { qkp } from '../api/profiles';
import { qkStorage } from '../api/infraStorage';
import { qkServers } from '../api/infraServers';
import { qkClusters } from '../api/infraClusters';
import { qkSql } from '../api/infraSql';
import { qkExchange } from '../api/infraExchange';
import { qkVsphere } from '../api/infraVsphere';
import type { Binding, ViewPage } from '../api/infra';
import type { Severity } from '../api/severity';
import type {
  Dashboard,
  Device,
  DevicePorts,
  DiscoveryResult,
  DiscoveryScan,
  Group,
  Page,
  PendingNotification,
  PublicSettings,
  Sensor,
  Tree,
  TopologyGraph,
  WsMessage,
} from '../api/types';
import {
  applyScanProgress,
  applyScanProgressToPage,
  bufferResult,
  clearBuffered,
  mergeResult,
} from './discovery';
import { applyOperationMessage } from './operationsCache';
import { patchTreeDevice, patchTreeGroup, patchTreeSensor, patchTreeDeviceFlags } from './tree';

/** Collects invalidations and flushes them in one batch, so bursts of WS messages stay cheap. */
export class InvalidationBatcher {
  private keys = new Map<string, QueryKey>();
  private timer: ReturnType<typeof setTimeout> | null = null;
  constructor(
    private readonly qc: QueryClient,
    private readonly delayMs = 400,
  ) {}

  add(key: QueryKey) {
    this.keys.set(JSON.stringify(key), key);
    if (!this.timer) this.timer = setTimeout(() => this.flush(), this.delayMs);
  }

  flush() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    const keys = [...this.keys.values()];
    this.keys.clear();
    for (const k of keys) void this.qc.invalidateQueries({ queryKey: k });
  }

  dispose() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.keys.clear();
  }
}

type Updater<T> = (old: T | undefined) => T | undefined;
type AnyQuery = Query<unknown, unknown, unknown, QueryKey>;

/**
 * Live writes made while a GET of the same query was in flight, per query client. That GET may
 * carry a snapshot the server took before the frame's event: when it succeeds, the writes are
 * applied again on top of its result (in order), so a frame is never overwritten by an older
 * snapshot. No request is added: a burst of frames during one GET is replayed once, when it lands.
 */
const replayLogs = new WeakMap<QueryClient, WeakMap<AnyQuery, Updater<unknown>[]>>();

function replayLog(qc: QueryClient): WeakMap<AnyQuery, Updater<unknown>[]> {
  let log = replayLogs.get(qc);
  if (log) return log;
  const m = (log = new WeakMap<AnyQuery, Updater<unknown>[]>());
  replayLogs.set(qc, m);
  qc.getQueryCache().subscribe((e) => {
    if (e.type !== 'updated') return;
    const writes = m.get(e.query);
    if (!writes) return;
    if (e.action.type === 'success' && !e.action.manual) {
      // the GET landed: re-apply the frames that arrived while it was in flight
      m.delete(e.query);
      qc.setQueryData<unknown>(e.query.queryKey, (old: unknown) =>
        writes.reduce<unknown>((acc, w) => w(acc), old),
      );
    } else if (e.query.state.fetchStatus === 'idle') {
      // failed or cancelled: the cache still holds the live writes (a revert restores the state
      // of the last manual write), nothing to replay
      m.delete(e.query);
    }
  });
  return log;
}

/**
 * Every live (WebSocket) write goes through here instead of `qc.setQueryData`. Same result as
 * `setQueryData(key, updater)`; when a GET of that exact query is in flight and the write changed
 * the data, the updater is kept and re-applied on the GET's result (see replayLog).
 */
export function liveSetQueryData<T>(qc: QueryClient, key: QueryKey, updater: Updater<T>): void {
  const query = qc.getQueryCache().get(qc.defaultQueryOptions({ queryKey: key }).queryHash) as
    AnyQuery | undefined;
  const before = query?.state.data;
  qc.setQueryData<T>(key, updater);
  if (!query || query.state.fetchStatus === 'idle' || query.state.data === before) return;
  const log = replayLog(qc);
  const writes = log.get(query) ?? [];
  writes.push(updater as Updater<unknown>);
  log.set(query, writes);
}

/** `qc.setQueriesData` for live writes: liveSetQueryData on every matching query. */
export function liveSetQueriesData<T>(
  qc: QueryClient,
  filters: QueryFilters,
  updater: Updater<T>,
): void {
  notifyManager.batch(() => {
    for (const q of qc.getQueryCache().findAll(filters)) liveSetQueryData(qc, q.queryKey, updater);
  });
}

/**
 * [1.10.0] ש7: the sensor without the additive `stuck` / `stuck_since` / `last_write_failed_at`
 * keys (a `sensor.update` follows a saved check: none of them applies any more).
 */
export function withoutStuck(s: Sensor): Sensor {
  if (!('stuck' in s) && !('stuck_since' in s) && !('last_write_failed_at' in s)) return s;
  const out = { ...s };
  delete out.stuck;
  delete out.stuck_since;
  delete out.last_write_failed_at;
  return out;
}

function patchPages<T extends { id: number }>(
  qc: QueryClient,
  prefix: string,
  id: number,
  fn: (item: T) => T,
) {
  liveSetQueriesData<Page<T>>(qc, { queryKey: [prefix] }, (old) => {
    if (!old || !Array.isArray(old.items)) return old;
    if (!old.items.some((x) => x.id === id)) return old;
    return { ...old, items: old.items.map((x) => (x.id === id ? fn(x) : x)) };
  });
}

/** [severity] Sets a sensor's current severity in the sensor, sensor lists and the dashboard. */
export function applySeverityToCache(qc: QueryClient, id: number, severity: Severity | null) {
  const patch = (s: Sensor): Sensor => (s.severity === severity ? s : { ...s, severity });
  liveSetQueryData<Sensor>(qc, qk.sensor(id), (old) => (old ? patch(old) : old));
  patchPages<Sensor>(qc, 'sensors', id, patch);
  liveSetQueryData<Dashboard>(qc, qk.dashboard, (old) =>
    old && old.problem_sensors.some((s) => s.id === id)
      ? { ...old, problem_sensors: old.problem_sensors.map((s) => (s.id === id ? patch(s) : s)) }
      : old,
  );
}

/** [grouping] Sets a sensor's pending notification in the sensor, lists, dashboard and tree. */
export function applyPendingToCache(
  qc: QueryClient,
  id: number,
  pending: PendingNotification | null,
) {
  const patch = (s: Sensor): Sensor => ({ ...s, pending_notification: pending });
  liveSetQueryData<Sensor>(qc, qk.sensor(id), (old) =>
    old
      ? {
          ...patch(old),
          // the per-rule list follows the summary when the hold ended
          pending_notifications: pending ? old.pending_notifications : [],
        }
      : old,
  );
  patchPages<Sensor>(qc, 'sensors', id, patch);
  liveSetQueryData<Dashboard>(qc, qk.dashboard, (old) => {
    if (!old) return old;
    const has = (l: Sensor[]) => l.some((s) => s.id === id);
    if (!has(old.problem_sensors) && !has(old.acknowledged_sensors ?? [])) return old;
    const map = (l: Sensor[]) => l.map((s) => (s.id === id ? patch(s) : s));
    return {
      ...old,
      problem_sensors: map(old.problem_sensors),
      acknowledged_sensors: map(old.acknowledged_sensors ?? []),
    };
  });
  liveSetQueryData<Tree>(qc, qk.tree, (old) =>
    old ? patchTreeSensor(old, id, { pending_notification: pending }) : old,
  );
}

/** Applies one WebSocket message to the TanStack Query cache. */
export function applyLiveMessage(
  qc: QueryClient,
  msg: WsMessage,
  batch: InvalidationBatcher,
): void {
  // [infra-F0] `infra.collection` (a device's source changed state, e.g. blocked → ok once an
  // accepted risk lets collection start): the cards that show that state follow it — the
  // accept answer itself still says "blocked" (QA S2 defect; S1 / S3 had the same gap)
  // (a frame type, not an i18n key: backticks keep it out of the i18n literal check)
  if ((msg.type as string) === `infra.collection`) {
    const c = (msg as unknown as { data?: { device_id?: number; source?: string } }).data;
    if (c?.source === 'storage_api') batch.add(qkStorage.all);
    else if (c?.source === 'vsphere') {
      // the cards only (not the VM list): the sources and each source
      batch.add(qkVsphere.sources);
      batch.add([...qkVsphere.all, 'source']);
    } else if (c?.source === 'winrm') {
      if (typeof c.device_id === 'number') batch.add(qkServers.host(c.device_id));
      batch.add([...qkServers.all, 'list']);
      // [infra-S4] a cluster device's state follows its serving node ("via node")
      batch.add(qkClusters.all);
    } else if (c?.source === 'ldap' || c?.source === 'psrp') {
      // [infra-S6] the organisation cards (option A / B collection state)
      batch.add(qkExchange.all);
    } else if (c?.source === 'db') {
      // [infra-S5] the instance cards (blocked → ok after an accepted risk)
      batch.add(qkSql.all);
    }
    return;
  }
  switch (msg.type) {
    case 'sensor.update': {
      // [2b-3] event sensors: their conditions change with the status/message.
      batch.add(qk.conditions(msg.data.id));
      const d = msg.data;
      const patchSensor = (s: Sensor): Sensor => ({
        // [1.10.0] ש7: a sensor that was just checked is not stuck any more
        ...withoutStuck(s),
        // [2b-1] any status change clears the acknowledgement (sensor.ack follows as well).
        acknowledgement:
          d.acknowledged === false || (d.status_changed && d.acknowledged !== true)
            ? null
            : s.acknowledgement,
        status: d.status,
        status_message: d.status_message,
        status_message_l10n: d.status_message_l10n ?? null,
        status_message_code: d.status_message_code ?? null,
        last_check_at: d.last_check_at,
        last_status_change_at: d.status_changed ? msg.ts : s.last_status_change_at,
        channels: s.channels.map((c) => {
          const u = d.channels.find((x) => x.key === c.key);
          return u ? { ...c, last_value: u.value, status: u.status } : c;
        }),
      });
      liveSetQueryData<Sensor>(qc, qk.sensor(d.id), (old) => (old ? patchSensor(old) : old));
      patchPages<Sensor>(qc, 'sensors', d.id, patchSensor);
      liveSetQueryData<Tree>(qc, qk.tree, (old) => {
        if (!old) return old;
        return patchTreeSensor(old, d.id, {
          status: d.status,
          status_message: d.status_message,
          status_message_l10n: d.status_message_l10n ?? null,
          status_message_code: d.status_message_code ?? null,
          last_check_at: d.last_check_at,
          ...(d.acknowledged !== undefined ? { acknowledged: d.acknowledged } : {}),
        });
      });
      // primary_value needs the primary channel key, which the tree node carries.
      liveSetQueryData<Tree>(qc, qk.tree, (old) => {
        if (!old) return old;
        let pv: number | null | undefined;
        const visit = (gs: Tree['groups']) => {
          for (const g of gs) {
            for (const dev of g.devices)
              for (const s of dev.sensors)
                if (s.id === d.id) pv = d.channels.find((c) => c.key === s.primary_channel)?.value;
            visit(g.children);
          }
        };
        visit(old.groups);
        return pv === undefined ? old : patchTreeSensor(old, d.id, { primary_value: pv });
      });
      batch.add(['history', d.id]);
      if (d.status_changed) batch.add(qk.dashboard);
      // ontap-views: the Views tab's rows carry the instance sensors' status and channel values
      scheduleViewRefetch(qc, d.device_id);
      break;
    }
    case 'event.created': {
      const ev = msg.data;
      // [severity] a status change carries the sensor's new current severity (null otherwise)
      if (ev.kind === 'status_change' && ev.sensor_id !== null && ev.severity !== undefined)
        applySeverityToCache(
          qc,
          ev.sensor_id,
          ev.new_status === 'down' || ev.new_status === 'warning' ? ev.severity : null,
        );
      if (ev.kind === 'status_change') {
        liveSetQueryData<Dashboard>(qc, qk.dashboard, (old) =>
          old && !old.recent_events.some((e) => e.id === ev.id)
            ? { ...old, recent_events: [ev, ...old.recent_events].slice(0, 20) }
            : old,
        );
        batch.add(qk.dashboard);
      }
      batch.add(['events']);
      break;
    }
    case 'event.updated': {
      // [if-noise] a flapping row's count / end changed: refetch the event lists
      batch.add(['events']);
      if (msg.data.kind === 'sensor_flapping') batch.add(['noisy-sensors']);
      break;
    }
    case 'device.status': {
      const { id, status, status_counts } = msg.data;
      liveSetQueryData<Tree>(qc, qk.tree, (old) =>
        old ? patchTreeDevice(old, id, { status, status_counts }) : old,
      );
      liveSetQueryData<Device>(qc, qk.device(id), (old) =>
        old ? { ...old, status, status_counts } : old,
      );
      patchPages<Device>(qc, 'devices', id, (x) => ({ ...x, status, status_counts }));
      liveSetQueriesData<TopologyGraph>(qc, { queryKey: ['topology'] }, (old) =>
        patchTopologyNode(old, id, { status }),
      );
      // [2b-1] Children whose effective parent is this device: parent_down may have changed
      // (it depends on the dependency sensor, so refetch instead of guessing).
      for (const childId of dependentDeviceIds(qc, id)) batch.add(['device', childId]);
      batch.add(qk.dashboard);
      break;
    }
    case 'group.status': {
      const { id, status, status_counts } = msg.data;
      liveSetQueryData<Tree>(qc, qk.tree, (old) =>
        old ? patchTreeGroup(old, id, { status, status_counts }) : old,
      );
      liveSetQueryData<Group>(qc, qk.group(id), (old) =>
        old ? { ...old, status, status_counts } : old,
      );
      patchPages<Group>(qc, 'groups', id, (x) => ({ ...x, status, status_counts }));
      break;
    }
    // [2b-3]
    case 'features.changed': {
      const features = msg.data.features;
      liveSetQueryData(qc, qk.publicSettings, (old: PublicSettings | undefined) =>
        old ? { ...old, features } : old,
      );
      batch.add(qk.publicSettings);
      batch.add(qk.settings);
      batch.add(qk.ingestStatus);
      batch.add(['device-ports']);
      batch.add(['assistant-settings']); // [3b]
      batch.add(['assistant-status']);
      batch.add(['assistant-knowledge']);
      // [severity] turning alert_severity on/off resolves / clears the current severities
      batch.add(qk.dashboard);
      batch.add(['sensors']);
      batch.add(['sensor']);
      batch.add(['incidents']);
      break;
    }
    // [severity] an active alert re-classified: patch it in place, then refetch the ordered lists
    case 'sensor.severity': {
      applySeverityToCache(qc, msg.data.id, msg.data.severity);
      batch.add(qk.dashboard);
      batch.add(['sensors']);
      batch.add(['incidents']);
      break;
    }
    case 'ingest.receiver':
      batch.add(qk.ingestStatus);
      break;
    // [3]
    case 'config_backup.update': {
      const { device_id, status } = msg.data;
      liveSetQueryData(qc, qk3.deviceConfig(device_id), () => status);
      batch.add(['config-backups']);
      batch.add(qk3.backupRunner);
      // [1.7.0] a finished attempt may have stored a version: the device's FIRST version (result
      // "ok", shown as "Changed") comes without `config_backup.changed` (api.md: non-initial
      // only), so the versions list, the diffs against the latest and the search refresh here
      if (!status.running) {
        batch.add(['config-versions', device_id]);
        batch.add(['config-diff', device_id]);
        batch.add(['config-backups-search']);
      }
      break;
    }
    case 'config_backup.changed':
      batch.add(['config-versions', msg.data.device_id]);
      batch.add(['config-diff', msg.data.device_id]);
      batch.add(['config-backups-search']);
      batch.add(qk3.deviceConfig(msg.data.device_id));
      batch.add(['timeline', msg.data.device_id]);
      break;
    case 'flows.exporter':
      batch.add(qk3.flowExporters);
      batch.add(qk3.flowStatus);
      break;
    case 'new_device.detected':
      batch.add(['new-devices']);
      batch.add(qk3.newDeviceStatus);
      break;
    case 'report.run':
      batch.add(['report-runs']);
      batch.add(qk3.reports);
      batch.add(qk3.reportRun(msg.data.run.id));
      break;
    case 'chat_ack.poller':
      batch.add(qk3.telegramStatus);
      break;
    // [3b]
    case 'assistant.state':
      batch.add(['assistant-status']);
      batch.add(['assistant-settings']);
      batch.add(['health']);
      break;
    case 'assistant.message':
      batch.add(['assistant-conversations']);
      batch.add(['assistant-conversation', msg.data.conversation_id]);
      batch.add(['assistant-status']);
      break;
    case 'incident.update':
      batch.add(['incidents']);
      batch.add(['incident', msg.data.incident.id]);
      break;
    case 'digest.ready':
      batch.add(['assistant-digests']);
      batch.add(['assistant-digest', msg.data.day]);
      break;
    case 'walk.update':
      break;
    case 'config.changed': {
      const { entity, id } = msg.data;
      if (entity === 'event_rule') {
        batch.add(['event-rules']);
        break;
      }
      if (entity === 'api_token') {
        batch.add(['tokens']);
        break;
      }
      // [3] entities that do not touch the tree
      if (entity === 'report') {
        batch.add(qk3.reports);
        batch.add(qk3.report(id));
        break;
      }
      if (entity === 'kiosk_screen') {
        batch.add(qk3.kioskScreens);
        break;
      }
      if (entity === 'flow_exporter') {
        batch.add(qk3.flowExporters);
        break;
      }
      if (entity === 'mac_allowlist') {
        batch.add(qk3.allowlist);
        break;
      }
      if (entity === 'config_backup') {
        batch.add(qk3.deviceConfig(id));
        batch.add(['config-backups']);
        break;
      }
      // [infra-S2] a storage source changed (one frame per binding, `id` = binding id; after a
      // check, accept, withdraw, bind or unbind): the cluster cards and the tree's warning marks
      if ((entity as string) === 'infra_storage_source') {
        batch.add(qkStorage.all);
        batch.add(qk.tree);
        break;
      }
      // [infra-S1] a vCenter source changed (check, accept, withdraw, …; `id` = binding id)
      if ((entity as string) === 'infra_vsphere_source') {
        batch.add(qkVsphere.all);
        batch.add(qk.tree);
        break;
      }
      // [infra-S4] a cluster source changed (`id` = binding id): its card, the node order, nodes
      if ((entity as string) === 'infra_cluster_source') {
        batch.add(qkClusters.all);
        batch.add(qk.tree);
        break;
      }
      // [infra-S6] an Exchange organisation changed (`id` = binding id; members, opt-in, privileges)
      if ((entity as string) === 'infra_exchange_org') {
        batch.add(qkExchange.all);
        batch.add(qk.tree);
        break;
      }
      // [infra-S5] a SQL Server source changed (`id` = binding id; check, accept, withdraw, AG device)
      if ((entity as string) === 'infra_sql_source') {
        batch.add(qkSql.all);
        batch.add(qk.tree);
        break;
      }
      // [infra-S3] a Windows host changed (`id` = device id): its card and the servers list
      if ((entity as string) === 'infra_winrm_host') {
        batch.add(qkServers.host(id));
        batch.add([...qkServers.all, 'list']);
        batch.add(qk.tree);
        break;
      }
      // Settings (time zone, default language) are public: refetch them if announced.
      if ((entity as string) === 'settings') {
        batch.add(qk.publicSettings);
        batch.add(qk.settings);
        batch.add(['maintenanceWindows']);
        break;
      }
      batch.add(qk.tree);
      batch.add(qk.dashboard);
      switch (entity) {
        case 'group':
          batch.add(['group', id]);
          batch.add(['groups']);
          break;
        case 'device':
          batch.add(['device', id]);
          batch.add(['devices']);
          batch.add(['sensors']);
          batch.add(['snmpInterfaces', id]);
          // [2b-2] port_inventory / arp_collect changes are normal device updates.
          batch.add(qk.devicePorts(id));
          break;
        case 'sensor':
          batch.add(['sensor', id]);
          batch.add(['sensors']);
          batch.add(['snmpInterfaces']);
          batch.add(['alertRules']);
          break;
        case 'alert_rule':
          batch.add(['alertRules']);
          break;
        case 'notification_channel':
          batch.add(qk.channels);
          break;
        case 'discovery_profile':
          batch.add(qk.discoveryProfiles);
          // [profiles] a saved discovery profile counts as a use of a connection profile
          batch.add(qkp.all);
          batch.add(['connectionProfileUsage']);
          break;
        case 'connection_profile':
          // [profiles] names and origins shown on group / device pages change on rename/delete
          batch.add(qkp.all);
          batch.add(['connectionProfile']);
          batch.add(['connectionProfileUsage']);
          batch.add(['group']);
          batch.add(['groups']);
          batch.add(['device']);
          batch.add(['devices']);
          batch.add(['scanInheritance']); // a profile edit can change "same" / "differs"
          break;
        case 'maintenance_window':
          batch.add(['maintenanceWindows']);
          batch.add(['maintenanceWindow', id]);
          batch.add(['occurrences', id]);
          batch.add(qk.maintenanceActive);
          break;
        case 'topology_link':
          batch.add(['topology']);
          batch.add(['topologyLinks']);
          break;
      }
      // Device/group changes can move dependencies, names and the topology graph.
      if (entity === 'device' || entity === 'group') {
        // [profiles] assignments change the "used by" counts and the import inheritance hint
        batch.add(qkp.all);
        batch.add(['scanInheritance']);
        batch.add(['connectionProfileUsage']);
        batch.add(['topology']);
        batch.add(['dependencySuggestions']);
      }
      break;
    }
    // [grouping] a sensor's hold started, changed reason or ended: patch it everywhere it shows
    case 'sensor.pending': {
      applyPendingToCache(qc, msg.data.id, msg.data.pending_notification);
      // the sensor page's per-rule list is not in the message
      batch.add(qk.sensor(msg.data.id));
      // A list request already in flight (the failure that started the hold also refetches the
      // sensors: severity, device incident) may have been answered before the hold's commit and
      // would overwrite the patch above with "no hold" for the whole delay: refetch the places
      // that show the line once more (invalidation cancels such a request and asks again).
      batch.add(['sensors']);
      batch.add(qk.dashboard);
      batch.add(qk.tree);
      break;
    }
    // [grouping] a device incident opened / changed / closed: lists, detail, the device (banner),
    // its sensors ("covered by incident"), the tree badge and the dashboard
    case 'device_incident.updated': {
      const i = msg.data;
      batch.add(['device-incidents']);
      batch.add(qk.deviceIncident(i.id));
      batch.add(qk.device(i.device_id));
      batch.add(qk.tree);
      batch.add(['sensors']);
      batch.add(['sensor']);
      batch.add(qk.dashboard);
      break;
    }
    case 'sensor.ack': {
      const { id, acknowledgement } = msg.data;
      const patch = (s: Sensor): Sensor => ({ ...s, acknowledgement });
      liveSetQueryData<Sensor>(qc, qk.sensor(id), (old) => (old ? patch(old) : old));
      patchPages<Sensor>(qc, 'sensors', id, patch);
      liveSetQueryData<Tree>(qc, qk.tree, (old) =>
        old ? patchTreeSensor(old, id, { acknowledged: acknowledgement !== null }) : old,
      );
      liveSetQueryData<Dashboard>(qc, qk.dashboard, (old) =>
        old ? applyAckToDashboard(old, id, acknowledgement) : old,
      );
      batch.add(qk.dashboard);
      break;
    }
    case 'maintenance.changed': {
      const { entered_device_ids, left_device_ids } = msg.data;
      liveSetQueryData<Tree>(qc, qk.tree, (old) => {
        if (!old) return old;
        let t = old;
        for (const id of entered_device_ids)
          t = patchTreeDeviceFlags(t, id, { in_maintenance: true });
        for (const id of left_device_ids)
          t = patchTreeDeviceFlags(t, id, { in_maintenance: false });
        return t;
      });
      // Per api.md: refetch tree/devices/sensors/dashboard (ends_at, window names, sensors flags).
      batch.add(qk.tree);
      batch.add(['devices']);
      batch.add(['device']);
      batch.add(['sensors']);
      batch.add(['sensor']);
      batch.add(qk.dashboard);
      batch.add(qk.maintenanceActive);
      batch.add(['maintenanceWindows']);
      batch.add(['topology']);
      break;
    }
    case 'topology.updated': {
      batch.add(['topology']);
      batch.add(['topologyLinks']);
      if (msg.data.reason === 'refresh') batch.add(['dependencySuggestions']);
      break;
    }
    case 'topology.refresh': {
      const r = msg.data.refresh;
      liveSetQueriesData<TopologyGraph>(qc, { queryKey: ['topology'] }, (old) =>
        old ? { ...old, last_refresh: r, refresh_running: r.status === 'running' } : old,
      );
      if (r.status !== 'running') batch.add(['topology']);
      break;
    }
    case 'ports.updated': {
      applyPortsUpdated(qc, msg.data, batch);
      notifyPortsUpdated(msg.data);
      break;
    }
    case 'templates.reloaded': {
      batch.add(qk.deviceTemplates);
      batch.add(['deviceTemplate']);
      break;
    }
    case 'discovery.progress': {
      const d = msg.data;
      const known = qc.getQueryData<DiscoveryScan>(qk.discoveryScan(d.scan_id));
      liveSetQueryData<DiscoveryScan>(qc, qk.discoveryScan(d.scan_id), (old) =>
        applyScanProgress(old, d, msg.ts),
      );
      liveSetQueriesData<Page<DiscoveryScan>>(qc, { queryKey: ['discoveryScans'] }, (old) =>
        applyScanProgressToPage(old, d, msg.ts),
      );
      // A scan we have not seen yet (e.g. started by a schedule or another admin).
      if (!known) batch.add(['discoveryScans']);
      break;
    }
    case 'discovery.result': {
      const { scan_id, result } = msg.data;
      // Always buffer: if the results query has no data yet or a fetch is in flight, the row is
      // merged into that fetch (withBuffered) instead of being lost.
      bufferResult(result);
      liveSetQueryData<DiscoveryResult[]>(qc, qk.discoveryResults(scan_id), (old) =>
        old ? mergeResult(old, result) : old,
      );
      break;
    }
    case 'discovery.finished': {
      const d = msg.data;
      liveSetQueryData<DiscoveryScan>(qc, qk.discoveryScan(d.scan_id), (old) =>
        applyScanProgress(old, d, msg.ts),
      );
      liveSetQueriesData<Page<DiscoveryScan>>(qc, { queryKey: ['discoveryScans'] }, (old) =>
        applyScanProgressToPage(old, d, msg.ts),
      );
      // Per api.md: refetch the scan and its results after discovery.finished (the refetch has
      // every row, so the live buffer is no longer needed).
      clearBuffered(d.scan_id);
      batch.add(qk.discoveryScan(d.scan_id));
      batch.add(qk.discoveryResults(d.scan_id));
      batch.add(['discoveryScans']);
      batch.add(qk.discoveryProfiles);
      break;
    }
    // [ops] My operations: the logic lives in lib/operationsCache.ts
    case 'operation.update':
    case 'operations.summary':
    case 'operation.removed':
    case 'operations.seen':
      applyOperationMessage(qc, msg, batch);
      break;
    default:
      break;
  }
}

/** Patches one device node of a topology graph (by device id). */
export function patchTopologyNode(
  g: TopologyGraph | undefined,
  deviceId: number,
  patch: { status?: Sensor['status']; in_maintenance?: boolean },
): TopologyGraph | undefined {
  if (!g || !g.nodes.some((n) => n.kind === 'device' && n.device_id === deviceId)) return g;
  return {
    ...g,
    nodes: g.nodes.map((n) =>
      n.kind === 'device' && n.device_id === deviceId ? { ...n, ...patch } : n,
    ),
  };
}

/**
 * Moves a sensor between the dashboard's problem and acknowledged lists in place
 * (the dashboard refetch that follows fixes ordering and limits).
 */
export function applyAckToDashboard(
  d: Dashboard,
  sensorId: number,
  ack: Sensor['acknowledgement'],
): Dashboard {
  const all = [...d.problem_sensors, ...d.acknowledged_sensors];
  const s = all.find((x) => x.id === sensorId);
  if (!s) return d;
  const next = { ...s, acknowledgement: ack };
  const problems = d.problem_sensors.filter((x) => x.id !== sensorId);
  const acked = d.acknowledged_sensors.filter((x) => x.id !== sensorId);
  const wasAcked = d.acknowledged_sensors.some((x) => x.id === sensorId);
  const wasProblem = problems.length !== d.problem_sensors.length;
  // [1.8.1] the exact count (the list holds 20 at most) follows the move
  const count = (delta: number) =>
    d.problem_count === undefined ? {} : { problem_count: Math.max(0, d.problem_count + delta) };
  if (ack) {
    return {
      ...d,
      ...count(wasProblem ? -1 : 0),
      problem_sensors: problems,
      acknowledged_sensors: [...acked, next],
      acknowledged_count: d.acknowledged_count + (wasAcked ? 0 : 1),
    };
  }
  const stillProblem = next.status === 'down' || next.status === 'warning';
  return {
    ...d,
    ...count((stillProblem ? 1 : 0) - (wasProblem ? 1 : 0)),
    problem_sensors: stillProblem ? [...problems, next] : problems,
    acknowledged_sensors: acked,
    acknowledged_count: Math.max(0, d.acknowledged_count - (wasAcked ? 1 : 0)),
  };
}

/** Ids of devices whose effective parent is `parentId` (from the tree and cached devices). */
export function dependentDeviceIds(qc: QueryClient, parentId: number): number[] {
  const ids = new Set<number>();
  const tree = qc.getQueryData<Tree>(qk.tree);
  const visit = (gs: Tree['groups']) => {
    for (const g of gs) {
      for (const d of g.devices) if (d.parent_device_id === parentId) ids.add(d.id);
      visit(g.children);
    }
  };
  if (tree) visit(tree.groups);
  for (const [, d] of qc.getQueriesData<Device>({ queryKey: ['device'] }))
    if (d && d.effective_dependency?.device_id === parentId) ids.add(d.id);
  return [...ids];
}

/**
 * [2b-2] ports.updated (a port/ARP run of one device finished).
 * - That device's ports view and port modals are invalidated; only an open (observed) view
 *   refetches, closed ones are just marked stale.
 * - When the device is a known ARP source, IPs on every other switch may have changed: all ports
 *   views/modals are marked stale (refetched on window focus or remount), and open ones refetch
 *   once ARP_REFETCH_MS after the first such update of a burst (scheduleArpRefetch).
 * - MAC searches are not invalidated (a new search or a remount refetches them).
 * A WebSocket reconnect still refetches everything (hooks/live.tsx).
 */
export function applyPortsUpdated(
  qc: QueryClient,
  d: { device_id: number; arp_source?: boolean },
  batch: InvalidationBatcher,
): void {
  batch.add(qk.devicePorts(d.device_id));
  batch.add(['port-detail', d.device_id]);
  // The server says whether the device collects ARP; older servers omit it → cached device data.
  const arp = typeof d.arp_source === 'boolean' ? d.arp_source : isArpSource(qc, d.device_id);
  if (arp) {
    void qc.invalidateQueries({ queryKey: ['device-ports'], refetchType: 'none' });
    void qc.invalidateQueries({ queryKey: ['port-detail'], refetchType: 'none' });
    scheduleArpRefetch(qc);
  }
}

/**
 * ontap-views: delay of the refetch of a device's view tables after a `sensor.update` of that
 * device. One collection writes its instance sensors in a few batches within about a second
 * (e.g. 40 volume sensors at their first evaluation after a bind), so a burst ends in one request
 * per open table instead of one per frame.
 */
export const VIEW_REFETCH_MS = 2_000;
const viewTimers = new WeakMap<
  QueryClient,
  { timer: ReturnType<typeof setTimeout>; devices: Set<number> }
>();

/**
 * The cached view pages (`['infra', 'view', bindingId, …]`) of a device: its bindings from the
 * cached binding list (`['infra', 'bindings', deviceId]`, the Views tab's own source), plus any
 * page whose rows belong to the device (a page fetched without that list, e.g. a card's table).
 */
export function deviceViewKeys(qc: QueryClient, deviceIds: Set<number>): QueryKey[] {
  const bindingIds = new Set<number>();
  for (const id of deviceIds)
    for (const b of qc.getQueryData<{ items: Binding[] }>(['infra', 'bindings', id])?.items ?? [])
      bindingIds.add(b.id);
  const keys: QueryKey[] = [];
  for (const [key, page] of qc.getQueriesData<ViewPage>({ queryKey: ['infra', 'view'] })) {
    const bid = key[2];
    if (
      (typeof bid === 'number' && bindingIds.has(bid)) ||
      page?.rows?.some((r) => deviceIds.has(r.device_id))
    )
      keys.push(key);
  }
  return keys;
}

/**
 * ontap-views: a `sensor.update` of a device marks its view tables stale, VIEW_REFETCH_MS after
 * the first frame of a burst (later frames of any device join it). Only open tables (active
 * observers) refetch; closed ones refetch when they mount. Without it a table stayed on the
 * page read at bind time — instance sensors still "unknown", channel cells empty — until a reload.
 */
export function scheduleViewRefetch(qc: QueryClient, deviceId: number): void {
  const pending = viewTimers.get(qc);
  if (pending) {
    pending.devices.add(deviceId);
    return;
  }
  const devices = new Set([deviceId]);
  const timer = setTimeout(() => {
    viewTimers.delete(qc);
    for (const key of deviceViewKeys(qc, devices))
      void qc.invalidateQueries({ queryKey: key, exact: true });
  }, VIEW_REFETCH_MS);
  viewTimers.set(qc, { timer, devices });
}

/** Cancels a pending view refetch (socket stopped / tests). */
export function cancelViewRefetch(qc: QueryClient): void {
  const p = viewTimers.get(qc);
  if (p) clearTimeout(p.timer);
  viewTimers.delete(qc);
}

/** [2b-2] Delay of the refetch of open ports views after an ARP source's run. */
export const ARP_REFETCH_MS = 30_000;
const arpTimers = new WeakMap<QueryClient, ReturnType<typeof setTimeout>>();

/**
 * Open ports views / port modals (active observers) refetch once, ARP_REFETCH_MS after the first
 * ARP-source update of a burst (later updates in the window join it), so a wall-screen dashboard
 * that never gets a focus event still shows fresh IPs. Closed queries are not refetched.
 */
export function scheduleArpRefetch(qc: QueryClient): void {
  if (arpTimers.has(qc)) return;
  arpTimers.set(
    qc,
    setTimeout(() => {
      arpTimers.delete(qc);
      void qc.refetchQueries({ queryKey: ['device-ports'], type: 'active' });
      void qc.refetchQueries({ queryKey: ['port-detail'], type: 'active' });
    }, ARP_REFETCH_MS),
  );
}

/** Cancels a pending ARP refetch (socket stopped / tests). */
export function cancelArpRefetch(qc: QueryClient): void {
  const t = arpTimers.get(qc);
  if (t) clearTimeout(t);
  arpTimers.delete(qc);
}

/** Whether a device collects ARP, from any cached copy of it (unknown → false). */
export function isArpSource(qc: QueryClient, deviceId: number): boolean {
  if (qc.getQueryData<Device>(qk.device(deviceId))?.arp_effective) return true;
  if (qc.getQueryData<DevicePorts>(qk.devicePorts(deviceId))?.arp_effective) return true;
  for (const [, page] of qc.getQueriesData<Page<Device>>({ queryKey: ['devices'] }))
    if (page?.items?.some((x) => x.id === deviceId && x.arp_effective)) return true;
  return false;
}

/** refetchOnWindowFocus for ports queries: only those marked stale by an ARP source's run. */
export function refetchIfInvalidated(query: { state: { isInvalidated: boolean } }): boolean {
  return query.state.isInvalidated;
}

// [2b-2] ports.updated listeners (the Refresh button stops its spinner on its device's message).
export type PortsUpdated = {
  device_id: number;
  ok: boolean;
  collected_at: string;
  arp_source?: boolean;
};
const portsListeners = new Set<(d: PortsUpdated) => void>();

export function onPortsUpdated(l: (d: PortsUpdated) => void): () => void {
  portsListeners.add(l);
  return () => portsListeners.delete(l);
}

function notifyPortsUpdated(d: PortsUpdated) {
  portsListeners.forEach((l) => l(d));
}
