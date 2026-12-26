// [1.11 stage B] H8: the device's one kind field (api.md § Device kind). Shown in the device's Templates
// tab, the Templates dialog and the Add sensor dialog: the kind, whether it is automatic or chosen
// manually, and (manual) what identification found. An admin changes it here (PUT, `null` = back to
// automatic). The kind decides which templates and sensor types are offered first.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { qk } from '../../api/endpoints';
import { DEVICE_KINDS, linksApi, qkLinks, type DeviceKindName } from '../../api/links';
import { qkInfra } from '../../api/infra';
import { useAuthOptional } from '../../hooks/auth';
import { errorMessage } from '../../lib/errors';
import { useToast } from '../toast';
import { Button, Select } from '../ui';

export function useDeviceKind(deviceId: number) {
  return useQuery({ queryKey: qkLinks.kind(deviceId), queryFn: () => linksApi.kind(deviceId) });
}

/** "Router" / "נתב" for a kind (an unknown value reads as "Unknown": no internal value is shown). */
export function useKindName() {
  const { t } = useTranslation();
  return (k: string | null | undefined) =>
    t(`links.kind.name.${(DEVICE_KINDS as readonly string[]).includes(k ?? '') ? k : 'unknown'}`);
}

export function DeviceKindLine({ deviceId }: { deviceId: number }) {
  const { t } = useTranslation();
  const isAdmin = useAuthOptional()?.isAdmin ?? false;
  const qc = useQueryClient();
  const toast = useToast();
  const kindName = useKindName();
  const q = useDeviceKind(deviceId);
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState<DeviceKindName>('unknown');
  const save = useMutation({
    mutationFn: (k: DeviceKindName | null) => linksApi.setKind(deviceId, k),
    onSuccess: (r) => {
      qc.setQueryData(qkLinks.kind(deviceId), r);
      // what the kind drives: the templates and types offered first; the 1.10 fields are dual-written
      void qc.invalidateQueries({ queryKey: ['links', 'templates', deviceId] });
      void qc.invalidateQueries({ queryKey: qkLinks.catalog(deviceId) });
      void qc.invalidateQueries({ queryKey: qk.device(deviceId) });
      void qc.invalidateQueries({ queryKey: qkInfra.bindings(deviceId) });
      void qc.invalidateQueries({ queryKey: qk.tree });
      toast.push('success', t('links.kind.saved'));
      setEditing(false);
    },
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });
  if (!q.data) return null;
  const k = q.data;
  const showDetected = k.source === 'manual';
  return (
    <div className="grid gap-1.5 text-[14px]" data-testid="device-kind">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-ink-muted">{t('links.kind.label')}:</span>
        <b data-testid="device-kind-name">{kindName(k.kind)}</b>
        <span
          className="text-[13px] text-ink-muted"
          data-testid="device-kind-source"
          data-source={k.source}
        >
          ({t(`links.kind.source.${k.source}`)})
        </span>
        {showDetected && (
          <span className="text-[13px] text-ink-muted" data-testid="device-kind-detected">
            ·{' '}
            {k.detected
              ? t('links.kind.detected', { kind: kindName(k.detected) })
              : t('links.kind.neverDetected')}
          </span>
        )}
        {isAdmin && !editing && (
          <Button
            size="sm"
            onClick={() => {
              setValue(k.kind);
              setEditing(true);
            }}
            data-testid="device-kind-change"
          >
            {t('links.kind.change')}
          </Button>
        )}
      </div>
      {isAdmin && editing && (
        <div className="flex flex-wrap items-center gap-2">
          <Select
            aria-label={t('links.kind.label')}
            value={value}
            onChange={(e) => setValue(e.target.value as DeviceKindName)}
            data-testid="device-kind-select"
            className="w-auto min-w-[12rem]"
          >
            {(k.kinds?.length ? k.kinds : DEVICE_KINDS).map((x) => (
              <option key={x} value={x}>
                {kindName(x)}
              </option>
            ))}
          </Select>
          <Button
            size="sm"
            variant="primary"
            busy={save.isPending && save.variables !== null}
            onClick={() => save.mutate(value)}
            data-testid="device-kind-save"
          >
            {t('links.kind.save')}
          </Button>
          {k.source === 'manual' && (
            <Button
              size="sm"
              busy={save.isPending && save.variables === null}
              onClick={() => save.mutate(null)}
              data-testid="device-kind-auto"
            >
              {t('links.kind.auto')}
            </Button>
          )}
          <Button size="sm" onClick={() => setEditing(false)}>
            {t('common.cancel')}
          </Button>
          <p className="m-0 basis-full text-xs text-ink-muted">{t('links.kind.hint')}</p>
        </div>
      )}
    </div>
  );
}
