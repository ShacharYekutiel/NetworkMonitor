import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { qk } from '../../api/endpoints';
import type { Port } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { errorMessage } from '../../lib/errors';
import { needsConfirm, portSensorApi, type PortSensorEffect } from '../../lib/portSensor';
import { useToast } from '../toast';
import { ConfirmDialog, cx } from '../ui';

type Choice = 'auto' | 'important' | 'not';

/**
 * [1.8.1] The confirmation before an importance change deletes the port's interface sensor(s),
 * built from the server's dry run (`POST …/importance/preview`).
 */
export function SensorDeleteConfirm({
  port,
  target,
  effect,
  busy,
  error,
  onConfirm,
  onClose,
}: {
  port: string;
  target: boolean | null;
  effect: PortSensorEffect | null;
  busy?: boolean;
  error?: unknown;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const del = effect?.sensor_deleted ?? [];
  return (
    <ConfirmDialog
      open={!!effect}
      title={t(del.length > 1 ? 'portSensor.confirmTitleMany' : 'portSensor.confirmTitle')}
      message={
        <span data-testid="port-sensor-confirm">
          {del.length === 1
            ? t('portSensor.confirmOne', { name: del[0].name, port })
            : t('portSensor.confirmMany', { n: del.length, port })}
          {target === null && <> {t('portSensor.confirmAuto')}</>}
        </span>
      }
      extra={
        del.length > 1 ? (
          <ul className="list-disc ps-5 text-sm" data-testid="port-sensor-confirm-list">
            {del.map((s) => (
              <li key={s.sensor_id}>{s.name}</li>
            ))}
          </ul>
        ) : undefined
      }
      confirmLabel={t(del.length > 1 ? 'portSensor.confirmButtonMany' : 'portSensor.confirmButton')}
      busy={busy}
      error={error}
      onConfirm={onConfirm}
      onClose={onClose}
    />
  );
}

/**
 * [if-noise] "Important port" in the port card: automatic (the Settings criteria, with why) or
 * the user's explicit choice; PUT …/ports/{if_index}/importance. Admins only; nothing is shown on
 * servers without the field.
 * [1.8.1] Marking important creates the port's interface sensor (toast + link); removing the mark
 * (or back to automatic when that deletes it) asks first, from the server's preview.
 */
export function ImportanceChooser({ deviceId, port }: { deviceId: number; port: Port }) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const navigate = useNavigate();
  const [confirm, setConfirm] = useState<{ v: boolean | null; effect: PortSensorEffect } | null>(
    null,
  );
  const [created, setCreated] = useState<{ id: number; name: string } | null>(null);
  const set = useMutation({
    mutationFn: (v: boolean | null) => portSensorApi.set(deviceId, port.if_index, v),
    onSuccess: (out) => {
      void qc.invalidateQueries({ queryKey: qk.devicePorts(deviceId) });
      void qc.invalidateQueries({ queryKey: ['port-detail', deviceId] });
      const e = out?.sensor_effect;
      const changed =
        !!e && (!!e.sensor_created || e.impact_raised.length + e.sensor_deleted.length > 0);
      if (changed) {
        void qc.invalidateQueries({ queryKey: ['sensors'] });
        void qc.invalidateQueries({ queryKey: qk.device(deviceId) });
        void qc.invalidateQueries({ queryKey: qk.tree });
      }
      setConfirm(null);
      const sc = e?.sensor_created;
      setCreated(sc && sc.sensor_id != null ? { id: sc.sensor_id, name: sc.name } : null);
      if (sc)
        toast.push(
          'success',
          t('portSensor.created', { port: port.name }),
          sc.sensor_id != null
            ? { label: t('portSensor.open'), onClick: () => navigate(`/sensors/${sc.sensor_id}`) }
            : undefined,
        );
      else if (e && e.impact_raised.length > 0)
        toast.push('success', t('portSensor.raised', { port: port.name }));
      else if (e && e.sensor_deleted.length > 0)
        toast.push(
          'success',
          e.sensor_deleted.length > 1
            ? t('portSensor.deletedMany', { n: e.sensor_deleted.length, port: port.name })
            : t('portSensor.deleted', { port: port.name }),
        );
      else toast.push('success', t('portImportance.saved'));
    },
    onError: (e) => {
      if (!confirm) toast.push('error', errorMessage(t, e)); // else shown in the dialog
    },
  });
  const check = useMutation({
    mutationFn: (v: boolean | null) => portSensorApi.preview(deviceId, port.if_index, v),
    onSuccess: (effect, v) => (needsConfirm(effect) ? setConfirm({ v, effect }) : set.mutate(v)),
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });
  if (!isAdmin || port.importance_override === undefined) return null;
  const value: Choice =
    port.importance_override === true
      ? 'important'
      : port.importance_override === false
        ? 'not'
        : 'auto';
  const reasons = (port.important_reasons ?? []).filter((r) => r !== 'marked');
  const auto =
    value === 'auto'
      ? port.important
        ? t('portImportance.autoImportant', {
            reasons: reasons.map((r) => t(`applyPorts.reason.${r}`)).join(', '),
          })
        : t('portImportance.autoNot')
      : '';
  const options: { v: Choice; label: string }[] = [
    { v: 'auto', label: t('portImportance.auto') },
    { v: 'important', label: t('portImportance.important') },
    { v: 'not', label: t('portImportance.not') },
  ];
  const busy = set.isPending || check.isPending;
  const choose = (o: Choice) => {
    const v = o === 'auto' ? null : o === 'important';
    // only removing the "important" mark can delete a sensor: ask the server first
    if (value === 'important') check.mutate(v);
    else set.mutate(v);
  };
  return (
    <section className="grid gap-2 border-t border-line pt-3.5" data-testid="importance-chooser">
      <h4 className="m-0 text-[13.5px] font-normal text-ink-muted">{t('portImportance.title')}</h4>
      <div
        role="radiogroup"
        aria-label={t('portImportance.title')}
        className="grid grid-cols-3 gap-1.5"
      >
        {options.map((o) => {
          const on = value === o.v;
          return (
            <button
              key={o.v}
              type="button"
              role="radio"
              aria-checked={on}
              disabled={busy}
              onClick={() => !on && choose(o.v)}
              className={cx(
                'flex h-10 items-center justify-center gap-2 rounded-md px-2.5 text-[13px] font-medium transition-colors',
                on ? 'bg-accent text-accent-on' : 'bg-chip text-ink hover:bg-surface-hover',
              )}
            >
              {o.label}
            </button>
          );
        })}
      </div>
      {auto && <span className="text-[12.5px] text-ink-muted">{auto}</span>}
      {created && value === 'important' && (
        <span className="text-[12.5px] text-ink-muted" data-testid="port-sensor-created">
          {t('portSensor.createdLine')}{' '}
          <Link
            to={`/sensors/${created.id}`}
            className="font-medium text-accent-ink hover:underline"
          >
            {created.name}
          </Link>
        </span>
      )}
      <span className="text-[12.5px] text-ink-subtle">{t('portImportance.hint')}</span>
      <SensorDeleteConfirm
        port={port.name}
        target={confirm?.v ?? null}
        effect={confirm?.effect ?? null}
        busy={set.isPending}
        error={set.error}
        onConfirm={() => confirm && set.mutate(confirm.v)}
        onClose={() => {
          setConfirm(null);
          set.reset();
        }}
      />
    </section>
  );
}
