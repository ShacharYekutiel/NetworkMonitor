// [infra-S1] S1-F4: the "source object" strip of a promoted VM or an ESXi host device (api.md
// `Device.infra_source`): the vCenter, power, host and tools of the inventory object; when the object
// no longer exists in vCenter, the mark and the user's choice (owner rule 4; lead ruling on S1-F4):
// keep = no request, the mark stays; pause = the device PATCH `enabled: false`; delete = the existing
// device delete behind its confirmation. Nothing is changed automatically.
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../../../api/client';
import { endpoints, qk } from '../../../api/endpoints';
import { infraSourceOf, vsphereApi } from '../../../api/infraVsphere';
import type { Device } from '../../../api/types';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime } from '../../../lib/format';
import { BanIcon } from '../../icons';
import { useToast } from '../../toast';
import { Button, ConfirmDialog, ErrorBox } from '../../ui';
import { PowerCell, ToolsCell } from './VmCells';

export function SourceObjectStrip({ device }: { device: Device }) {
  const ti = useInfraT();
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const on = useInfraFeature('infra_virtualization').on;
  const toast = useToast();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const src = infraSourceOf(device);
  const obj = useQuery({
    queryKey: ['infra', 'vsphere', 'object', src?.object_id ?? 0],
    queryFn: () => vsphereApi.object(src!.object_id),
    enabled: on && !!src,
    staleTime: 30_000,
  });
  const [kept, setKept] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const pause = useMutation({
    mutationFn: () => api.patch<Device>(`/devices/${device.id}`, { enabled: false }),
    onSuccess: (d) => {
      qc.setQueryData(qk.device(device.id), d);
      void qc.invalidateQueries({ queryKey: qk.tree });
      toast.push('success', ti('s1.strip.paused'));
    },
  });
  const del = useMutation({
    mutationFn: () => endpoints.deleteDevice(device.id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.tree });
      qc.removeQueries({ queryKey: qk.device(device.id) });
      toast.push('success', t('common.deleted'));
      navigate(`/groups/${device.group_id}`);
    },
  });
  if (!on || !src) return null;
  const o = obj.data;
  return (
    <section
      className="grid gap-2 rounded-xl bg-surface px-4 py-3 shadow-card"
      data-testid="source-strip"
      data-exists={src.exists}
    >
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-[13.5px]">
        <span className="font-semibold">
          {ti('s1.strip.title')} · {ti(`s1.strip.type.${src.type}`)}
        </span>
        <span>
          <span className="text-ink-muted">{ti('s1.strip.source')}: </span>
          <Link to={`/devices/${src.source_device_id}`} className="text-accent-ink hover:underline">
            <bdi dir="auto">{src.source_name}</bdi>
          </Link>
        </span>
        {o && src.type === 'vm' && (
          <>
            <span className="inline-flex items-center gap-1">
              <span className="text-ink-muted">{ti('s1.strip.power')}: </span>
              <PowerCell o={o} />
            </span>
            {o.host && (
              <span>
                <span className="text-ink-muted">{ti('s1.strip.host')}: </span>
                {o.host.device_id ? (
                  <Link
                    to={`/devices/${o.host.device_id}`}
                    className="text-accent-ink hover:underline"
                  >
                    <bdi dir="auto">{o.host.name}</bdi>
                  </Link>
                ) : (
                  <bdi dir="auto">{o.host.name}</bdi>
                )}
              </span>
            )}
            <span className="inline-flex min-w-0 items-center gap-1">
              <span className="text-ink-muted">{ti('s1.strip.tools')}: </span>
              <ToolsCell o={o} />
            </span>
          </>
        )}
      </div>
      {!src.exists && (
        <div className="grid gap-2 rounded-lg bg-chip px-3 py-2.5" data-testid="source-gone">
          <span className="inline-flex items-center gap-1.5 text-[13.5px] font-semibold">
            <BanIcon size={14} />
            {src.deleted_at
              ? ti('s1.strip.gone', { time: formatDateTime(src.deleted_at) })
              : ti('s1.strip.goneNoTime')}
          </span>
          {isAdmin && !kept && (
            <>
              <span className="text-[13px] text-ink-muted">{ti('s1.strip.choose')}</span>
              <div className="flex flex-wrap gap-2">
                <Button size="sm" onClick={() => setKept(true)} data-testid="source-keep">
                  {ti('s1.strip.keep')}
                </Button>
                {device.enabled && (
                  <Button
                    size="sm"
                    busy={pause.isPending}
                    onClick={() => pause.mutate()}
                    data-testid="source-pause"
                  >
                    {ti('s1.strip.pause')}
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="danger"
                  onClick={() => setConfirmDelete(true)}
                  data-testid="source-delete"
                >
                  {ti('s1.strip.delete')}
                </Button>
              </div>
            </>
          )}
          {kept && (
            <span className="text-[13px] text-ink-muted" data-testid="source-kept">
              {ti('s1.strip.kept')}
            </span>
          )}
          <ErrorBox error={pause.error} />
        </div>
      )}
      <ConfirmDialog
        open={confirmDelete}
        title={t('devices.deleteTitle')}
        message={t('devices.deleteConfirm', { name: device.name })}
        confirmLabel={t('common.delete')}
        busy={del.isPending}
        error={del.error}
        onConfirm={() => del.mutate()}
        onClose={() => setConfirmDelete(false)}
      />
    </section>
  );
}
