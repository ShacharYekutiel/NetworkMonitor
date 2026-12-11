// [infra-S4] S4-F2: the "Failover cluster" card of a cluster device page (server layout, `infra_kind
// = service`; api.md § [infra-S4] `ClusterSource`, `GET /api/infra/clusters[/{binding_id}]`, nodes
// preview / confirm / unlink, node order; architecture § IT.9.1, § IT.9.4): the cluster facts
// (name, FQDN, quorum, functional level, version and support), the collection line "via node X" (or
// blocked / failed, with each node's failure and time), the nodes with their state, whether they
// can collect, their privilege state and OS version, the node order editor, new nodes ("add /
// link…": the node preview with link / create / skip, group, optional `windows_server`) and the
// unlink of a member node (confirm; the device itself is untouched). Shown while `infra_servers`
// is ON for a device with a cluster binding; nothing is requested while it is OFF. Viewers see the
// card, no actions.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  CLUSTER_NODE_TEMPLATE,
  clustersApi,
  qkClusters,
  type ClusterNodeAction,
  type ClusterNodeItem,
  type ClusterSource,
} from '../../../api/infraClusters';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { GroupSelect } from '../../EntityForms';
import { StatusGlyph } from '../../Status';
import { useToast } from '../../toast';
import {
  Button,
  Card,
  Checkbox,
  ConfirmDialog,
  ErrorBox,
  Loading,
  Modal,
  Notice,
  Select,
} from '../../ui';
import {
  ClusterNodeState,
  clusterNodeActions,
  clusterNodeChoice,
} from '../bindings/ClusterBindBlock';
import { SupportText } from '../bindings/SupportText';
import { VersionBadge } from '../bindings/VersionBadge';
import { NodeOrder } from './NodeOrder';
import { NetCause } from '../../NetCause';

/** Every cluster binding of this device (one card each). */
export function FailoverClusterCards({ deviceId }: { deviceId: number }) {
  const on = useInfraFeature('infra_servers').on;
  const q = useQuery({
    queryKey: qkClusters.list,
    queryFn: clustersApi.list,
    enabled: on,
    staleTime: 30_000,
  });
  if (!on || q.error) return null;
  const mine = (q.data?.items ?? []).filter((s) => s.device_id === deviceId);
  return (
    <>
      {mine.map((s) => (
        <FailoverClusterCard key={s.binding_id} initial={s} />
      ))}
    </>
  );
}

/** "Collected via node X", or why the cluster's collection fails / is blocked. */
export function ViaNodeLine({ s }: { s: ClusterSource }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const c = s.collection;
  const via = c?.via_device_name ?? s.collection_device?.name ?? null;
  if (c && (c.state === 'failed' || c.state === 'backoff' || (c.state as string) === 'blocked'))
    return (
      <Notice tone="warning" className="text-[13px]">
        <span
          data-testid="cluster-collection"
          data-state={c.state}
          className="inline-flex items-start gap-1.5"
        >
          <span className="mt-0.5 shrink-0">
            <StatusGlyph status="down" size={14} />
          </span>
          <span>
            {via ? ti('s4.card.failedVia', { node: via }) : ti('s4.card.failed')}{' '}
            {serverText(c.error, c.error_l10n, i18n.language)}
          </span>
        </span>
        <NetCause cause={c.cause} hints={c.hints} className="mt-1" />
      </Notice>
    );
  if (s.stale)
    return (
      <Notice tone="warning" className="text-[13px]">
        <span data-testid="cluster-stale">{ti('s4.card.stale')}</span>
      </Notice>
    );
  if (!via) return null;
  return (
    <p
      className="m-0 text-[13px] text-ink-muted"
      data-testid="cluster-collection"
      data-state={c?.state ?? 'ok'}
    >
      {ti('s4.card.via', { node: via })}
      {c?.last_success_at && (
        <> · {ti('s3.card.lastSuccess', { time: formatDateTime(c.last_success_at) })}</>
      )}
    </p>
  );
}

function NodesDialog({
  s,
  onClose,
  onDone,
}: {
  s: ClusterSource;
  onClose: () => void;
  onDone: (n: ClusterSource) => void;
}) {
  const ti = useInfraT();
  const toast = useToast();
  const pv = useQuery({
    queryKey: qkClusters.nodesPreview(s.binding_id),
    queryFn: () => clustersApi.nodesPreview(s.binding_id),
  });
  const [groupId, setGroupId] = useState<number | null>(null);
  const [serverTemplate, setServerTemplate] = useState(true);
  const [overrides, setOverrides] = useState<Record<string, ClusterNodeAction>>({});
  const items = pv.data?.items ?? [];
  const confirm = useMutation({
    mutationFn: (body: Parameters<typeof clustersApi.confirm>[1]) =>
      clustersApi.confirm(s.binding_id, body),
    onSuccess: (r) => {
      toast.push(
        'success',
        ti('s4.card.confirmed', {
          created: formatNumber(r.created, 0),
          linked: formatNumber(r.linked, 0),
        }),
      );
      onDone(r.source);
    },
  });
  const body = () => {
    const o: Record<string, ClusterNodeAction> = {};
    for (const n of items) {
      const v = overrides[n.name];
      if (v && v !== n.proposed && clusterNodeActions(n).includes(v)) o[n.name] = v;
    }
    return {
      group_id: groupId!,
      ...(serverTemplate ? { templates: [CLUSTER_NODE_TEMPLATE] } : {}),
      ...(Object.keys(o).length ? { overrides: o } : {}),
    };
  };
  const offered = items.filter((n) => clusterNodeActions(n).length > 0);
  return (
    <Modal
      open
      wide
      title={ti('s4.card.nodesTitle', { name: s.cluster.name ?? s.device_name })}
      onClose={onClose}
      testId="cluster-nodes-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="primary"
            disabled={groupId === null || offered.length === 0}
            busy={confirm.isPending}
            onClick={() => confirm.mutate(body())}
            data-testid="cluster-nodes-confirm"
          >
            {ti('s4.card.confirm')}
          </Button>
        </>
      }
    >
      {pv.isLoading && <Loading />}
      <ErrorBox error={pv.error} />
      <div className="grid gap-3">
        <ul className="m-0 grid list-none divide-y divide-line rounded-lg border border-line p-0 text-[13.5px]">
          {items.map((n) => {
            const actions = clusterNodeActions(n);
            const choice = clusterNodeChoice(n, overrides);
            return (
              <li
                key={n.name}
                className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2"
                data-testid="cluster-confirm-node"
                data-name={n.name}
              >
                <bdi dir="ltr" className="font-medium">
                  {n.name}
                </bdi>
                <ClusterNodeState state={n.state} />
                <span className="min-w-0 flex-1 text-xs text-ink-muted">
                  {n.ambiguous ? (
                    <span className="text-status-warning" data-testid="cluster-node-ambiguous">
                      {ti('s4.bind.ambiguous')}
                    </span>
                  ) : n.match ? (
                    ti('s4.bind.matches', {
                      name: n.match.device_name,
                      by: ti(`s4.bind.by.${n.match.by}`),
                    })
                  ) : null}
                </span>
                {actions.length === 0 ? (
                  <span className="text-xs text-ink-muted">{ti('s4.bind.existing')}</span>
                ) : (
                  <Select
                    value={choice ?? ''}
                    onChange={(e) =>
                      setOverrides({ ...overrides, [n.name]: e.target.value as ClusterNodeAction })
                    }
                    aria-label={ti('s4.bind.actionFor', { name: n.name })}
                    className="w-auto min-w-[10rem] py-1 text-[13px]"
                    data-testid="cluster-node-action"
                  >
                    {actions.map((x) => (
                      <option key={x} value={x}>
                        {ti(`s4.bind.action.${x}`)}
                      </option>
                    ))}
                  </Select>
                )}
              </li>
            );
          })}
        </ul>
        <label className="block min-w-0 sm:max-w-sm">
          <span className="mb-1.5 block text-[13.5px] text-ink-muted">
            {ti('s4.bind.group')}
            <span className="ms-0.5 text-status-down">*</span>
          </span>
          <span data-testid="cluster-nodes-group">
            <GroupSelect
              value={groupId}
              onChange={setGroupId}
              allowRoot
              rootLabel={ti('s1.promoteDlg.chooseGroup')}
            />
          </span>
        </label>
        <Checkbox
          label={ti('s4.bind.serverTemplate')}
          checked={serverTemplate}
          onChange={setServerTemplate}
        />
        <ErrorBox error={confirm.error} />
      </div>
    </Modal>
  );
}

export function FailoverClusterCard({ initial }: { initial: ClusterSource }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const b = initial.binding_id;
  const q = useQuery({
    queryKey: qkClusters.one(b),
    queryFn: () => clustersApi.one(b),
    initialData: initial,
    staleTime: 15_000,
  });
  const s = q.data;
  const [dialog, setDialog] = useState<'nodes' | null>(null);
  const [unlinking, setUnlinking] = useState<ClusterNodeItem | null>(null);
  const put = (n: ClusterSource) => {
    qc.setQueryData(qkClusters.one(b), n);
    void qc.invalidateQueries({ queryKey: qkClusters.list });
    setDialog(null);
  };
  const order = useMutation({
    mutationFn: (ids: number[]) => clustersApi.nodeOrder(b, ids),
    onSuccess: (n) => {
      put(n);
      toast.push('success', ti('s4.card.orderSaved'));
    },
  });
  const unlink = useMutation({
    mutationFn: (deviceId: number) => clustersApi.unlink(b, deviceId),
    onSuccess: (n) => {
      put(n);
      setUnlinking(null);
    },
  });
  const members = s.nodes.filter((n) => n.device_id !== null);
  const nameOf = (id: number) => s.nodes.find((n) => n.device_id === id)?.name ?? `#${id}`;
  const c = s.cluster;
  return (
    <Card title={ti('s4.card.title')}>
      <div className="grid gap-5" data-testid="cluster-card" data-binding={b}>
        <div className="grid gap-1.5">
          <div
            className="flex flex-wrap items-center gap-2 text-[14px]"
            data-testid="cluster-facts"
          >
            <bdi dir="ltr" className="font-medium">
              {c.fqdn ?? c.name ?? s.device_name}
            </bdi>
            <VersionBadge status={s.version_status} phase={s.support?.phase} />
            <SupportText support={s.support} />
          </div>
          <p className="m-0 text-[13px] text-ink-muted">
            {c.quorum_type && (
              <span data-testid="cluster-quorum">
                {ti('s4.bind.quorum', { type: c.quorum_type })}
              </span>
            )}
            {c.quorum_type && c.functional_level !== null && ' · '}
            {c.functional_level !== null && ti('s4.bind.level', { level: c.functional_level })}
          </p>
          <ViaNodeLine s={s} />
        </div>

        <section className="grid gap-2" data-testid="cluster-nodes">
          <h3 className="m-0 text-[15px] font-semibold">{ti('s4.bind.nodesTitle')}</h3>
          <ul className="m-0 grid list-none divide-y divide-line p-0 text-[13.5px]">
            {s.nodes.map((n) => (
              <li
                key={n.name}
                className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 py-2"
                data-testid="cluster-card-node"
                data-name={n.name}
              >
                <bdi dir="ltr" className="font-medium">
                  {n.name}
                </bdi>
                <ClusterNodeState state={n.state} />
                {n.device_id !== null ? (
                  <span
                    className="text-xs text-ink-muted"
                    data-testid="cluster-node-collecting"
                    data-collecting={String(n.collecting)}
                  >
                    {n.collecting === null
                      ? ''
                      : n.collecting
                        ? ti('s4.card.collectingYes')
                        : ti('s4.card.collectingNo')}
                  </span>
                ) : (
                  <span
                    className="text-xs text-status-warning"
                    data-testid="cluster-node-not-device"
                  >
                    {ti('s4.card.notDevice')}
                  </span>
                )}
                {n.privilege_state && (
                  <span
                    className="text-xs text-ink-muted"
                    data-testid="cluster-node-priv"
                    data-state={n.privilege_state}
                  >
                    {ti(`s1.priv.state.${n.privilege_state}`)}
                  </span>
                )}
                {n.os_version && (
                  <bdi dir="ltr" className="text-xs text-ink-muted">
                    {n.os_version}
                  </bdi>
                )}
                <span className="flex-1" />
                {isAdmin && n.device_id !== null && (
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setUnlinking(n)}
                    data-testid="cluster-node-unlink"
                  >
                    {ti('s4.card.unlink')}
                  </Button>
                )}
              </li>
            ))}
          </ul>
          {s.new_nodes > 0 && (
            <p
              className="m-0 flex flex-wrap items-center gap-2 text-[13px] text-status-warning"
              data-testid="cluster-new-nodes"
            >
              {ti('s4.card.newNodes', { count: s.new_nodes, n: formatNumber(s.new_nodes, 0) })}
              {isAdmin && (
                <Button
                  size="sm"
                  onClick={() => setDialog('nodes')}
                  data-testid="cluster-nodes-open"
                >
                  {ti('s4.card.addNodes')}
                </Button>
              )}
            </p>
          )}
          {s.evicted_with_device > 0 && (
            <p className="m-0 text-[13px] text-ink-muted" data-testid="cluster-evicted">
              {ti('s4.card.evicted', {
                count: s.evicted_with_device,
                n: formatNumber(s.evicted_with_device, 0),
              })}
            </p>
          )}
        </section>

        {s.node_failures.length > 0 && (
          <section className="grid gap-1" data-testid="cluster-failures">
            <h3 className="m-0 text-[15px] font-semibold">{ti('s4.card.failuresTitle')}</h3>
            <ul className="m-0 grid list-none gap-0.5 p-0 text-[13px]">
              {s.node_failures.map((f) => (
                <li key={f.device_id} data-testid="cluster-failure" data-device={f.device_id}>
                  <bdi dir="ltr" className="font-medium">
                    {nameOf(f.device_id)}
                  </bdi>
                  <span className="text-ink-muted">
                    {' — '}
                    {ti('s4.card.failure', {
                      step: f.step,
                      class: f.class,
                      time: formatDateTime(f.at),
                    })}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        )}

        {members.length > 1 && (
          <NodeOrder
            key={s.node_order.join(',')}
            members={members.map((n) => ({ id: n.device_id!, name: n.name }))}
            order={s.node_order}
            canEdit={isAdmin}
            busy={order.isPending}
            onSave={(ids) => order.mutate(ids)}
          />
        )}
        <ErrorBox error={order.error ?? unlink.error} />
      </div>
      {dialog === 'nodes' && <NodesDialog s={s} onClose={() => setDialog(null)} onDone={put} />}
      <ConfirmDialog
        open={!!unlinking}
        title={ti('s4.card.unlinkTitle', { name: unlinking?.name ?? '' })}
        message={ti('s4.card.unlinkBody')}
        confirmLabel={ti('s4.card.unlink')}
        onConfirm={() => unlinking?.device_id != null && unlink.mutate(unlinking.device_id)}
        onClose={() => setUnlinking(null)}
        busy={unlink.isPending}
      />
    </Card>
  );
}
