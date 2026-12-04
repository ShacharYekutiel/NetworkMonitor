// [infra-S4] S4-F3: a cluster node's server page (architecture § IT.9.4; api.md § [infra-S4] and
// `WinrmHost.cluster_member`, 6e3d396). Two lines under the Windows card:
// - the strip "Member of cluster X — collecting for the cluster: yes / no" (the node's `collecting`
//   in its cluster's `ClusterSource`), linking to the cluster device;
// - on a server known to be a cluster node with no cluster binding yet (`cluster_member` with both
//   values null), the banner "This server is in a failover cluster — set up cluster monitoring":
//   admins choose the cluster device (an existing device, or a new service device — name, address,
//   group) and the bind dialog opens with `windows_failover_cluster` and this server as the seed.
// Only while `infra_servers` is ON (the WinrmHost is not asked otherwise); viewers see the strip and
// the banner's text, no action.
import { useState } from 'react';
import { Link } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { endpoints, qk, type DeviceInput } from '../../../api/endpoints';
import {
  CLUSTER_NODE_TEMPLATE,
  CLUSTER_TEMPLATE,
  clustersApi,
  qkClusters,
} from '../../../api/infraClusters';
import { factBool, useBindings } from './ServerStrips';
import type { WinrmHost } from '../../../api/infraServers';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { ModeRadios } from '../../CredentialModePicker';
import { DevicePicker } from '../../Dependency';
import { GroupSelect } from '../../EntityForms';
import { Banner } from '../../kit';
import { Button, ErrorBox, Field, Input, Modal } from '../../ui';
import { BindDialog } from '../bindings/BindingsTab';

/** "Member of cluster X — collecting for the cluster: yes / no". */
export function ClusterMemberStrip({ host }: { host: WinrmHost }) {
  const ti = useInfraT();
  const cm = host.cluster_member;
  const clusterId = cm?.cluster_device_id ?? null;
  const q = useQuery({
    queryKey: qkClusters.list,
    queryFn: clustersApi.list,
    enabled: clusterId !== null,
    staleTime: 30_000,
  });
  if (!cm || clusterId === null) return null;
  const src = q.data?.items.find((s) => s.device_id === clusterId);
  const me = src?.nodes.find((n) => n.device_id === host.device_id);
  const collecting = me?.collecting ?? null;
  const via = src?.collection?.via_device_id ?? src?.collection_device?.id ?? null;
  return (
    <p
      className="m-0 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13.5px]"
      data-testid="cluster-member-strip"
    >
      <span>
        {ti('s4.member.of')}{' '}
        <Link to={`/devices/${clusterId}`} className="font-medium text-accent-ink hover:underline">
          <bdi dir="auto">{cm.cluster_name ?? `#${clusterId}`}</bdi>
        </Link>
      </span>
      {collecting !== null && (
        <span
          className="text-ink-muted"
          data-testid="cluster-member-collecting"
          data-collecting={String(collecting)}
        >
          {' — '}
          {collecting ? ti('s4.member.collectingYes') : ti('s4.member.collectingNo')}
          {via === host.device_id && <> · {ti('s4.member.serving')}</>}
        </span>
      )}
    </p>
  );
}

/** Choose (or create) the cluster device, then the bind dialog with this server as seed. */
function SetupDialog({ host, onClose }: { host: WinrmHost; onClose: () => void }) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [mode, setMode] = useState<'new' | 'existing'>('new');
  const [existing, setExisting] = useState<number | null>(null);
  const [name, setName] = useState('');
  const [addr, setAddr] = useState('');
  const [group, setGroup] = useState<number | null>(null);
  const [clusterDevice, setClusterDevice] = useState<number | null>(null);
  // the device this dialog created (not an existing one chosen): asked about if nothing is applied
  const [created, setCreated] = useState<{ id: number; name: string } | null>(null);
  const [applied, setApplied] = useState(false);
  const [asking, setAsking] = useState(false);
  const create = useMutation({
    mutationFn: (body: DeviceInput & { infra_kind: 'service' }) => endpoints.createDevice(body),
    onSuccess: (d) => {
      setCreated({ id: d.id, name: d.name });
      setClusterDevice(d.id);
    },
  });
  const del = useMutation({
    mutationFn: (id: number) => endpoints.deleteDevice(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.tree });
      onClose();
    },
  });
  if (asking && created)
    return (
      <Modal
        open
        title={ti('s4.member.leftTitle')}
        onClose={() => onClose()}
        testId="cluster-setup-left"
        footer={
          <>
            <Button onClick={onClose} data-testid="cluster-setup-keep">
              {ti('s4.member.keep')}
            </Button>
            <Button
              variant="danger"
              autoFocus
              busy={del.isPending}
              onClick={() => del.mutate(created.id)}
              data-testid="cluster-setup-delete"
            >
              {ti('s4.member.delete')}
            </Button>
          </>
        }
      >
        <p className="m-0 text-[13.5px]">{ti('s4.member.leftBody', { name: created.name })}</p>
        <ErrorBox error={del.error} />
      </Modal>
    );
  if (clusterDevice !== null)
    return (
      <BindDialog
        deviceId={clusterDevice}
        initialTemplate={CLUSTER_TEMPLATE}
        initialSeed={host.device_id}
        onApplied={() => setApplied(true)}
        onClose={() => {
          // closed without applying right after creating the device: keep it, or delete it?
          if (created && !applied) setAsking(true);
          else onClose();
        }}
      />
    );
  const ok =
    mode === 'existing' ? existing !== null : !!name.trim() && !!addr.trim() && group !== null;
  return (
    <Modal
      open
      title={ti('s4.member.setupTitle')}
      onClose={onClose}
      testId="cluster-setup-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="primary"
            disabled={!ok}
            busy={create.isPending}
            onClick={() =>
              mode === 'existing'
                ? setClusterDevice(existing)
                : create.mutate({
                    name: name.trim(),
                    host: addr.trim(),
                    group_id: group!,
                    infra_kind: 'service',
                  })
            }
            data-testid="cluster-setup-next"
          >
            {ti('s4.member.next')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        <p className="m-0 text-[13.5px]">{ti('s4.member.setupBody', { name: host.device_name })}</p>
        <ModeRadios
          label={ti('s4.member.device')}
          value={mode}
          onChange={setMode}
          options={[
            { value: 'new', label: ti('s4.member.deviceNew') },
            { value: 'existing', label: ti('s4.member.deviceExisting') },
          ]}
          testId="cluster-setup-mode"
          wrap
        />
        {mode === 'existing' ? (
          <Field label={ti('s4.member.device')}>
            <DevicePicker
              value={existing}
              onChange={setExisting}
              exclude={[host.device_id]}
              label={ti('s4.member.device')}
            />
          </Field>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={ti('s4.member.name')} required>
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                maxLength={128}
                dir="auto"
                data-testid="cluster-setup-name"
              />
            </Field>
            <Field label={ti('s4.member.address')} hint={ti('s4.member.addressHint')} required>
              <Input
                value={addr}
                onChange={(e) => setAddr(e.target.value)}
                maxLength={255}
                dir="ltr"
                className="font-mono"
                data-testid="cluster-setup-host"
              />
            </Field>
            <label className="block min-w-0 sm:col-span-2 sm:max-w-sm">
              <span className="mb-1.5 block text-[13.5px] text-ink-muted">
                {ti('s4.member.group')}
                <span className="ms-0.5 text-status-down">*</span>
              </span>
              <span data-testid="cluster-setup-group">
                <GroupSelect
                  value={group}
                  onChange={setGroup}
                  allowRoot
                  rootLabel={ti('s1.promoteDlg.chooseGroup')}
                />
              </span>
            </label>
          </div>
        )}
        <ErrorBox error={create.error} />
      </div>
    </Modal>
  );
}

/** The banner on a cluster node with no cluster binding yet. */
export function SetupClusterBanner({ host }: { host: WinrmHost }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const [open, setOpen] = useState(false);
  const cm = host.cluster_member;
  // the S4-04 fact of the server's windows_server binding (1547a29), or the host's own reading of it
  const bindings = useBindings(host.device_id);
  const fact = (bindings.data?.items ?? []).some(
    (b) =>
      b.template_id === CLUSTER_NODE_TEMPLATE &&
      factBool(b.detected_facts, 'cluster_member') === true,
  );
  const inCluster = fact || (!!cm && cm.cluster_device_id === null && cm.cluster_name === null);
  // a cluster binding already binds this server (its member_of cluster device) → no banner
  const bound = !!cm && cm.cluster_device_id !== null;
  if (!inCluster || bound) return null;
  return (
    <>
      <Banner
        tone="info"
        title={ti('s4.member.bannerTitle')}
        actions={
          isAdmin ? (
            <Button
              size="sm"
              variant="primary"
              onClick={() => setOpen(true)}
              data-testid="cluster-setup-open"
            >
              {ti('s4.member.bannerAction')}
            </Button>
          ) : undefined
        }
      >
        <span data-testid="cluster-setup-banner">{ti('s4.member.bannerBody')}</span>
      </Banner>
      {open && <SetupDialog host={host} onClose={() => setOpen(false)} />}
    </>
  );
}
