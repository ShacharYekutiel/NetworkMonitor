import { originText } from '../lib/credentials';
import { useSnmpOriginVersion } from '../hooks/snmpOriginVersion';
import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../api/endpoints';
import type { StatusCounts, TreeGroup } from '../api/types';
import { Breadcrumbs } from '../components/Breadcrumbs';
import { DeviceFormModal, GroupFormModal } from '../components/EntityForms';
import { NoiseOverrideCard } from '../components/noise/NoiseOverride';
import { GroupingCard } from '../components/grouping/GroupingOverride';
import { EditIcon, FolderIcon, MoveIcon, PlusIcon, TrashIcon, XIcon } from '../components/icons';
import { CHECKBOX, DeviceTileIcon, EmptyState } from '../components/kit';
import { StatusBadge, StatusDot } from '../components/Status';
import { AddMaintenanceButton, MaintenanceBadge, useScheduleText } from '../components/Maintenance';
import { useToast } from '../components/toast';
import {
  Button,
  Card,
  ConfirmDialog,
  ErrorBox,
  GroupList,
  GroupTitle,
  KeyValue,
  ListRow,
  Loading,
  Ltr,
  PageHeader,
  TAG,
  TAG_TONE,
  cx,
} from '../components/ui';
import { useAuth } from '../hooks/auth';
import { useTree } from '../hooks/queries';
import { findGroup } from '../lib/tree';
import { useEntityMenu } from '../components/treemenu/TreeContextMenu';
import { useTreeMove } from '../components/treemenu/TreeMove';
import { refKey, selectedRefs, type MoveRef } from '../lib/treeMove';

/** Devices in a group and all of its subgroups. */
function deviceCount(g: TreeGroup): number {
  return g.devices.length + g.children.reduce((n, c) => n + deviceCount(c), 0);
}

const PROBLEM_TAGS = [
  ['down', TAG_TONE.down],
  ['warning', TAG_TONE.warning],
  ['unreachable', TAG_TONE.neutral],
] as const;

/** "1 down", "2 warnings" tags of a row (prototype group rows); nothing when all is well. */
function ProblemTags({ counts }: { counts: StatusCounts }) {
  const { t } = useTranslation();
  return (
    <>
      {PROBLEM_TAGS.filter(([k]) => counts[k] > 0).map(([k, tone]) => (
        <span key={k} className={cx(TAG, tone)}>
          {t(`groups.tag.${k}`, { count: counts[k] })}
        </span>
      ))}
    </>
  );
}

export function GroupPage() {
  const { id: idParam } = useParams();
  const id = Number(idParam);
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const navigate = useNavigate();
  const menu = useEntityMenu();
  const qc = useQueryClient();
  const toast = useToast();
  const schedule = useScheduleText();
  const group = useQuery({ queryKey: qk.group(id), queryFn: () => endpoints.group(id) });
  const snmpVersion = useSnmpOriginVersion(
    group.data?.effective_snmp,
    group.data?.snmp_credentials,
  );
  const devices = useQuery({
    queryKey: qk.devices({ group_id: id }),
    queryFn: () => endpoints.devices({ group_id: id }),
  });
  const windowsQuery = { scope: 'group', group_id: id };
  const windows = useQuery({
    queryKey: qk.maintenanceWindows(windowsQuery),
    queryFn: () => endpoints.maintenanceWindows(windowsQuery),
  });
  const tree = useTree();
  const node = tree.data ? findGroup(tree.data.groups, id) : null;

  const [editing, setEditing] = useState(false);
  const [addSub, setAddSub] = useState(false);
  const [addDevice, setAddDevice] = useState(false);
  const [deleting, setDeleting] = useState(false);
  // [tree-move] admins tick subgroups / devices here and move them with "Move to…"
  const mover = useTreeMove();
  const canMove = !!mover?.canMove;
  const [picked, setPicked] = useState<ReadonlySet<string>>(() => new Set());
  useEffect(() => setPicked(new Set()), [id]);

  const del = useMutation({
    mutationFn: () => endpoints.deleteGroup(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.tree });
      void qc.invalidateQueries({ queryKey: qk.dashboard });
      qc.removeQueries({ queryKey: qk.group(id) });
      toast.push('success', t('common.deleted'));
      navigate(group.data?.parent_id ? `/groups/${group.data.parent_id}` : '/');
    },
  });

  if (group.isLoading) return <Loading />;
  if (group.error || !group.data) return <ErrorBox error={group.error} />;
  const g = group.data;
  const dep = g.dependency;
  const ownWindows = (windows.data?.items ?? []).filter((w) => w.enabled && w.group_id === g.id);
  // only rows still listed here count (moved ones leave the page)
  const listed = new Set([
    ...(node?.children ?? []).map((c) => refKey({ kind: 'group', id: c.id })),
    ...(devices.data?.items ?? []).map((d) => refKey({ kind: 'device', id: d.id })),
  ]);
  const pickedNow = [...picked].filter((k) => listed.has(k));
  const pick = (ref: MoveRef, name: string) =>
    canMove ? (
      <input
        type="checkbox"
        className={CHECKBOX}
        checked={picked.has(refKey(ref))}
        onChange={(e) =>
          setPicked((prev) => {
            const next = new Set(prev);
            if (e.target.checked) next.add(refKey(ref));
            else next.delete(refKey(ref));
            return next;
          })
        }
        aria-label={t('treeMove.selectItem', { name })}
        data-testid="move-select"
      />
    ) : undefined;

  const dependsOn =
    dep?.mode === 'device' && dep.device_id !== null ? (
      <Link
        {...menu({ kind: 'device', id: dep.device_id })}
        className="font-display font-medium text-ink hover:underline"
        to={`/devices/${dep.device_id}`}
      >
        <Ltr>{dep.device_name}</Ltr>
      </Link>
    ) : (
      t(dep?.mode === 'none' ? 'dependency.modes.none' : 'dependency.modes.inheritParent')
    );

  return (
    <div>
      <PageHeader
        breadcrumbs={<Breadcrumbs groupId={g.parent_id} />}
        title={
          <>
            <span
              {...menu({ kind: 'group', id: g.id })}
              className="truncate"
              data-testid="group-title"
            >
              {g.name}
            </span>
            <StatusBadge status={g.status} />
          </>
        }
        subtitle={
          <span className="inline-flex flex-wrap items-center gap-x-1.5">
            {g.description && <span>{g.description} ·</span>}
            {node && <span>{t('dashboard.deviceCount', { count: deviceCount(node) })} ·</span>}
            <span>{t('dashboard.sensorCount', { count: g.status_counts.total })}</span>
            {dep?.mode === 'device' && dep.device_name && (
              <span>
                · {t('groups.dependsOn')} <Ltr className="font-display">{dep.device_name}</Ltr>
              </span>
            )}
          </span>
        }
        actions={
          isAdmin && (
            <>
              <Button onClick={() => setAddDevice(true)} variant="primary">
                <PlusIcon size={14} /> {t('devices.add')}
              </Button>
              <Button onClick={() => setAddSub(true)}>
                <PlusIcon size={14} /> {t('groups.addSub')}
              </Button>
              <AddMaintenanceButton defaults={{ scope: 'group', group_id: g.id, name: g.name }} />
              <Button onClick={() => setEditing(true)}>
                <EditIcon size={14} /> {t('common.edit')}
              </Button>
              <Button variant="danger" onClick={() => setDeleting(true)}>
                <TrashIcon size={14} /> {t('common.delete')}
              </Button>
            </>
          )
        }
      />

      {canMove && pickedNow.length > 0 && (
        <div
          role="toolbar"
          aria-label={t('treeMove.selection')}
          data-testid="group-selection-bar"
          className="mb-4 flex flex-wrap items-center gap-2 rounded-2xl bg-accent-soft px-4 py-2.5 text-sm"
        >
          <span className="min-w-0 flex-1 font-medium" aria-live="polite">
            {t('treeMove.selected', { count: pickedNow.length })}
          </span>
          <Button
            size="sm"
            onClick={() => mover?.openPicker(selectedRefs(pickedNow))}
            data-testid="group-selection-move"
          >
            <MoveIcon size={13} className="rtl:-scale-x-100" /> {t('treeMenu.action.moveTo')}
          </Button>
          <Button size="sm" onClick={() => setPicked(new Set())}>
            <XIcon size={13} /> {t('treeMove.clearSelection')}
          </Button>
        </div>
      )}

      {/* prototype .two: the lists at the start, the dependency card at the end */}
      <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
        <div className="grid min-w-0 gap-[26px]">
          {node && node.children.length > 0 && (
            <section aria-labelledby="grp-sub">
              <GroupTitle id="grp-sub">{t('groups.subgroups')}</GroupTitle>
              <GroupList>
                {node.children.map((c) => (
                  <ListRow
                    key={c.id}
                    testId="subgroup-row"
                    lead={pick({ kind: 'group', id: c.id }, c.name)}
                    rowProps={menu({ kind: 'group', id: c.id })}
                    to={`/groups/${c.id}`}
                    icon={<FolderIcon size={18} strokeWidth={1.8} />}
                    title={c.name}
                    subtitle={`${t('dashboard.deviceCount', { count: deviceCount(c) })} · ${t('dashboard.sensorCount', { count: c.status_counts.total })}`}
                    end={
                      <span className="flex shrink-0 flex-wrap items-center gap-1.5">
                        <ProblemTags counts={c.status_counts} />
                        <StatusDot status={c.status} className="ms-1 h-2.5 w-2.5" />
                      </span>
                    }
                  />
                ))}
              </GroupList>
            </section>
          )}

          <section aria-labelledby="grp-dev">
            <GroupTitle id="grp-dev">{t('groups.devices')}</GroupTitle>
            {devices.isLoading && <Loading />}
            <ErrorBox error={devices.error} />
            {devices.data && !devices.data.items.length && (
              <Card>
                <EmptyState icon={FolderIcon} title={t('devices.none')} />
              </Card>
            )}
            {devices.data && devices.data.items.length > 0 && (
              <GroupList>
                {devices.data.items.map((d) => {
                  const model = [d.identity?.vendor, d.identity?.model].filter(Boolean).join(' ');
                  return (
                    <ListRow
                      key={d.id}
                      testId="device-row"
                      lead={pick({ kind: 'device', id: d.id }, d.name)}
                      rowProps={menu({ kind: 'device', id: d.id })}
                      to={`/devices/${d.id}`}
                      icon={<DeviceTileIcon cls={d.effective_class} name={d.name} />}
                      title={
                        <bdi dir="ltr" className="font-display">
                          {d.name}
                        </bdi>
                      }
                      subtitle={
                        <bdi dir="ltr" className="font-display">
                          {model ? `${model} · ${d.host}` : d.host}
                        </bdi>
                      }
                      end={
                        <span className="flex shrink-0 flex-wrap items-center gap-1.5">
                          {d.in_maintenance && (
                            <MaintenanceBadge
                              compact
                              endsAt={d.maintenance?.ends_at}
                              name={d.maintenance?.name}
                            />
                          )}
                          <ProblemTags counts={d.status_counts} />
                          <StatusDot status={d.status} className="ms-1 h-2.5 w-2.5" />
                        </span>
                      }
                    />
                  );
                })}
              </GroupList>
            )}
          </section>
        </div>

        <div className="grid min-w-0 gap-4 xl:mt-[50px]">
          <Card
            title={t('dependency.title')}
            actions={
              isAdmin && (
                <Button size="sm" onClick={() => setEditing(true)}>
                  <EditIcon size={13} /> {t('groups.editDependency')}
                </Button>
              )
            }
          >
            <p className="m-0 mb-4 text-[13.5px] text-ink-muted">{t('dependency.groupHint')}</p>
            <KeyValue
              items={[
                { k: t('groups.dependsOn'), v: dependsOn, testId: 'group-dependency' },
                ...(dep?.mode === 'device'
                  ? [
                      {
                        k: t('dependency.sensor'),
                        v: dep.sensor_name ?? t('dependency.sensorAuto'),
                      },
                    ]
                  : []),
                {
                  k: t('groups.maintenance'),
                  v: ownWindows.length ? (
                    <span className="grid gap-1">
                      {ownWindows.map((w) => (
                        <span key={w.id}>{schedule(w)}</span>
                      ))}
                    </span>
                  ) : (
                    '—'
                  ),
                },
                // [profiles] origin of the effective credentials, with the SNMP version when known
                {
                  k: t('snmp.label'),
                  v: originText(g.effective_snmp, t) + (snmpVersion ? ` (${snmpVersion})` : ''),
                  testId: 'group-snmp-origin',
                },
                { k: 'SSH', v: originText(g.effective_ssh, t), testId: 'group-ssh-origin' },
              ]}
            />
          </Card>
          {/* [if-noise] a group-level override of the event-log noise protection */}
          <NoiseOverrideCard
            effective={g.effective_event_noise}
            level="group"
            selfId={g.id}
            onEdit={isAdmin ? () => setEditing(true) : undefined}
          />
          {/* [grouping] a group-level override of the alert grouping (or one it inherits) */}
          <GroupingCard
            effective={g.effective_alert_grouping}
            level="group"
            selfId={g.id}
            onEdit={isAdmin ? () => setEditing(true) : undefined}
          />
        </div>
      </div>

      <GroupFormModal open={editing} onClose={() => setEditing(false)} group={g} />
      <GroupFormModal open={addSub} onClose={() => setAddSub(false)} parentId={g.id} />
      <DeviceFormModal
        open={addDevice}
        onClose={() => setAddDevice(false)}
        groupId={g.id}
        onCreated={(d) => navigate(`/devices/${d.id}`)}
      />
      <ConfirmDialog
        open={deleting}
        title={t('groups.deleteTitle')}
        message={t('groups.deleteConfirm', { name: g.name, count: g.status_counts.total })}
        onConfirm={() => del.mutate()}
        onClose={() => setDeleting(false)}
        busy={del.isPending}
        error={del.error}
      />
    </div>
  );
}
