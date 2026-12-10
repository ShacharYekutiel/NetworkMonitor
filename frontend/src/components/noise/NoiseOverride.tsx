// [if-noise] Per-sensor / device / group override of the event-log noise protections (debounce,
// flapping collapse): the editor of the sensor / device / group forms, the card that shows what
// applies and where it comes from, the quick-action dialog and the sensor bulk dialog.
import { useEffect, useState, type ReactNode } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../../api/endpoints';
import {
  type EffectiveEventNoise,
  type EventNoiseOverride,
  type NoiseMode,
  type NoiseResolved,
} from '../../api/types';
import {
  BULK_KEEP,
  bulkNoiseErrors,
  bulkNoiseInput,
  decidedByOverride,
  noiseFormErrors,
  noiseFormFrom,
  noiseFormToInput,
  type BulkNoiseForm,
  type NoiseForm,
  type NoiseKey,
  type NoiseLevel,
  type ValueChoice,
} from '../../lib/noiseOverride';
import { useToast } from '../toast';
import {
  DialogProgress,
  DialogProgressFooter,
  useConfirmed,
  useOperationDialog,
} from '../operations/OperationDialog';
import { countersLine } from '../../lib/operations';
import { useInitOnOpen } from '../../hooks/initOnOpen';
import { Button, ErrorBox, Field, Input, Modal, Select, TAG, TAG_TONE, cx } from '../ui';
import {
  OverrideCard,
  OverrideFieldset,
  OverrideModeSelect,
  inheritPlaceholder,
  sourceText,
  type OverrideCardRow,
} from '../InheritedOverride';

/** "On" / "Off" / "3" / "120 s" */
function valueText(t: TFunction, key: NoiseKey, value: boolean | number): string {
  if (key === 'debounce' || key === 'flap')
    return t(value ? 'noiseOv.value.on' : 'noiseOv.value.off');
  if (key === 'debounce_min_s') return t('noiseOv.seconds', { count: Number(value) });
  return String(value);
}

export { sourceText };

const KEY_LABEL: Record<NoiseKey, string> = {
  debounce: 'noiseOv.key.debounce',
  flap: 'noiseOv.key.flap',
  debounce_polls: 'noiseOv.key.polls',
  debounce_min_s: 'noiseOv.key.minS',
};

function nowHint(
  t: TFunction,
  eff: EffectiveEventNoise | null | undefined,
  key: NoiseKey,
  self: NoiseLevel,
  selfId?: number,
): ReactNode {
  if (!eff) return undefined;
  const r = eff[key] as NoiseResolved<boolean | number>;
  return t('noiseOv.now', {
    value: valueText(t, key, r.value),
    source: sourceText(t, r, self, selfId),
  });
}

const ModeSelect = OverrideModeSelect;

/**
 * The editor (sensor / device / group form). `effective` is what applies to the SAVED item: the
 * hints say what "Inherit" gives now and where it comes from.
 */
export function NoiseOverrideFields({
  value,
  onChange,
  level,
  effective,
  selfId,
  testId = 'noise-override',
}: {
  value: NoiseForm;
  onChange: (f: NoiseForm) => void;
  level: NoiseLevel;
  effective?: EffectiveEventNoise | null;
  selfId?: number;
  testId?: string;
}) {
  const { t } = useTranslation();
  const err = noiseFormErrors(value);
  // the placeholder shows the inherited value only while this level does not decide it
  const inherited = (key: 'debounce_polls' | 'debounce_min_s') => {
    const r = effective?.[key];
    return inheritPlaceholder(t, r, level, selfId, r ? valueText(t, key, r.value) : '');
  };
  return (
    <OverrideFieldset
      title={t('noiseOv.title')}
      intro={t(`noiseOv.intro.${level}`)}
      testId={testId}
    >
      <Field
        label={t('noise.debounce')}
        hint={nowHint(t, effective, 'debounce', level, selfId)}
        help="help.noiseOverride.debounce"
      >
        <ModeSelect
          testId={`${testId}-debounce`}
          value={value.debounce}
          onChange={(v) => onChange({ ...value, debounce: v as NoiseMode })}
        />
      </Field>
      <Field
        label={t('noise.flap')}
        hint={nowHint(t, effective, 'flap', level, selfId)}
        help="help.noiseOverride.flap"
      >
        <ModeSelect
          testId={`${testId}-flap`}
          value={value.flap}
          onChange={(v) => onChange({ ...value, flap: v as NoiseMode })}
        />
      </Field>
      {value.debounce !== 'off' && (
        <>
          <Field
            label={t('noise.polls')}
            help="help.noiseOverride.polls"
            hint={
              err.polls ? (
                <span className="text-status-down">{t('noise.pollsErr')}</span>
              ) : (
                t('noiseOv.valueHint')
              )
            }
          >
            <Input
              type="number"
              min={1}
              max={10}
              dir="ltr"
              data-testid={`${testId}-polls`}
              value={value.polls}
              placeholder={inherited('debounce_polls')}
              onChange={(e) => onChange({ ...value, polls: e.target.value })}
            />
          </Field>
          <Field
            label={t('noise.minS')}
            help="help.noiseOverride.minS"
            hint={
              err.minS ? (
                <span className="text-status-down">{t('noise.minSErr')}</span>
              ) : (
                t('noiseOv.valueHint')
              )
            }
          >
            <Input
              type="number"
              min={0}
              max={3600}
              dir="ltr"
              data-testid={`${testId}-min-s`}
              value={value.minS}
              placeholder={inherited('debounce_min_s')}
              onChange={(e) => onChange({ ...value, minS: e.target.value })}
            />
          </Field>
        </>
      )}
    </OverrideFieldset>
  );
}

/**
 * Sensor / device / group page: what applies when some level (not the global settings) decides,
 * with the source. Nothing while every value is the global setting.
 */
export function NoiseOverrideCard({
  effective,
  level,
  selfId,
  onEdit,
}: {
  effective?: EffectiveEventNoise | null;
  level: NoiseLevel;
  selfId?: number;
  onEdit?: () => void;
}) {
  const { t } = useTranslation();
  const decided = decidedByOverride(effective);
  if (!effective || !decided.length) return null;
  const rows: OverrideCardRow[] = (
    ['debounce', 'flap', 'debounce_polls', 'debounce_min_s'] as NoiseKey[]
  )
    .filter((k) => k === 'debounce' || k === 'flap' || decided.some((d) => d.key === k))
    .map((k) => {
      const r = effective[k] as NoiseResolved<boolean | number>;
      return {
        key: k,
        label: t(KEY_LABEL[k]),
        value: valueText(t, k, r.value),
        resolved: r,
        off: r.value === false,
      };
    });
  return (
    <OverrideCard
      title={t('noiseOv.cardTitle')}
      rows={rows}
      level={level}
      selfId={selfId}
      hint={t('noiseOv.cardHint')}
      onEdit={onEdit}
      testId="noise-override-card"
      rowTestId="noise-override"
      editTestId="noise-override-edit"
    />
  );
}

/** A small "Custom" tag when the item has its own override. */
export function NoiseOverrideTag({ title }: { title?: string }) {
  const { t } = useTranslation();
  return (
    <span className={cx(TAG, TAG_TONE.accent)} title={title} data-testid="noise-override-tag">
      {t('noiseOv.tag')}
    </span>
  );
}

/** Quick edit of one sensor's override (noisiest sensors table, sensor page card). */
export function SensorNoiseModal({
  open,
  onClose,
  sensor,
}: {
  open: boolean;
  onClose: () => void;
  sensor: {
    id: number;
    name: string;
    device_id: number;
    event_noise?: EventNoiseOverride;
    effective_event_noise?: EffectiveEventNoise | null;
  };
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState<NoiseForm>(noiseFormFrom(sensor.event_noise));
  // [1.9] the override as the form opened: the base of the "only what changed" keys (a refetch
  // after someone else's change must not make their value look like ours to revert)
  const [base, setBase] = useState(sensor.event_noise);
  useInitOnOpen(open, sensor.id, () => {
    setBase(sensor.event_noise);
    setForm(noiseFormFrom(sensor.event_noise));
  });
  const err = noiseFormErrors(form);
  const body = noiseFormToInput(form, base);
  const m = useMutation({
    mutationFn: () => endpoints.updateSensor(sensor.id, { event_noise: body }),
    onSuccess: (s) => {
      qc.setQueryData(qk.sensor(s.id), s);
      void qc.invalidateQueries({ queryKey: ['sensors'] });
      void qc.invalidateQueries({ queryKey: ['noisy-sensors'] });
      void qc.invalidateQueries({ queryKey: qk.device(sensor.device_id) });
      void qc.invalidateQueries({ queryKey: ['events'] });
      toast.push('success', t('common.saved'));
      onClose();
    },
  });
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t('noiseOv.modalTitle', { name: sensor.name })}
      testId="sensor-noise-modal"
      wide
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant="primary"
            busy={m.isPending}
            disabled={err.polls || err.minS || !body}
            onClick={() => m.mutate()}
          >
            {t('common.save')}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <NoiseOverrideFields
          value={form}
          onChange={setForm}
          level="sensor"
          selfId={sensor.id}
          effective={sensor.effective_event_noise}
        />
        <ErrorBox error={m.error} />
      </div>
    </Modal>
  );
}

function ValueChoiceField({
  label,
  value,
  onChange,
  min,
  max,
  error,
  errorText,
  testId,
}: {
  label: string;
  value: ValueChoice;
  onChange: (v: ValueChoice) => void;
  min: number;
  max: number;
  error: boolean;
  errorText: string;
  testId: string;
}) {
  const { t } = useTranslation();
  return (
    <Field
      label={label}
      hint={error ? <span className="text-status-down">{errorText}</span> : undefined}
    >
      <div className="flex gap-2">
        <Select
          value={value.mode}
          data-testid={`${testId}-mode`}
          onChange={(e) => onChange({ ...value, mode: e.target.value as ValueChoice['mode'] })}
        >
          <option value="keep">{t('noiseOv.bulk.leave')}</option>
          <option value="inherit">{t('noiseOv.mode.inherit')}</option>
          <option value="set">{t('noiseOv.bulk.set')}</option>
        </Select>
        {value.mode === 'set' && (
          <Input
            type="number"
            min={min}
            max={max}
            dir="ltr"
            className="w-28"
            aria-label={label}
            data-testid={testId}
            value={value.value}
            onChange={(e) => onChange({ ...value, value: e.target.value })}
          />
        )}
      </div>
    </Field>
  );
}

/** Sensor bulk bar: "Noise protection…" ([ops] the sensors.bulk_event_noise operation). */
export function BulkNoiseModal({
  open,
  onClose,
  sensorIds: currentIds,
  deviceId,
  onDone,
}: {
  open: boolean;
  onClose: () => void;
  sensorIds: number[];
  deviceId?: number;
  onDone?: () => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [form, setForm] = useState<BulkNoiseForm>(BULK_KEEP);
  useEffect(() => {
    if (open) setForm(BULK_KEEP);
  }, [open]);
  const err = bulkNoiseErrors(form);
  const body = bulkNoiseInput(form);
  // [ops] the count the user confirmed stays in the title while the operation runs
  const [sensorIds, freeze] = useConfirmed(open, currentIds);
  const count = sensorIds.length;
  // [ops] one sensors.bulk_event_noise operation; the old onSuccess runs at its finish
  const d = useOperationDialog(open, () => {
    void qc.invalidateQueries({ queryKey: ['sensors'] });
    void qc.invalidateQueries({ queryKey: ['sensor'] });
    void qc.invalidateQueries({ queryKey: ['noisy-sensors'] });
    if (deviceId !== undefined) void qc.invalidateQueries({ queryKey: qk.device(deviceId) });
    onDone?.();
  });
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t('noiseOv.bulk.title', { count })}
      testId="bulk-noise"
      wide
      footer={
        d.op ? (
          <DialogProgressFooter onClose={onClose} />
        ) : (
          <>
            <Button onClick={onClose}>{t('common.cancel')}</Button>
            <Button
              variant="primary"
              busy={d.pending}
              disabled={!body || !count}
              onClick={() => {
                freeze();
                d.run('sensors.bulk_event_noise', {
                  sensor_ids: currentIds,
                  event_noise: body ?? {},
                });
              }}
            >
              {t('impact.apply')}
            </Button>
          </>
        )
      }
    >
      {d.op ? (
        <DialogProgress
          dialog={d}
          onClose={onClose}
          resultText={(op) => (
            <>
              {t('noiseOv.bulk.done', { count: op.counters.updated ?? 0 })}
              {(op.counters.skipped_passive ?? 0) > 0 && (
                <span className="block text-[13px] text-ink-muted">{countersLine(t, op)}</span>
              )}
            </>
          )}
        />
      ) : (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label={t('noise.debounce')}>
            <ModeSelect
              keep
              testId="bulk-noise-debounce"
              value={form.debounce}
              onChange={(v) => setForm({ ...form, debounce: v })}
            />
          </Field>
          <Field label={t('noise.flap')}>
            <ModeSelect
              keep
              testId="bulk-noise-flap"
              value={form.flap}
              onChange={(v) => setForm({ ...form, flap: v })}
            />
          </Field>
          <ValueChoiceField
            label={t('noise.polls')}
            value={form.polls}
            onChange={(v) => setForm({ ...form, polls: v })}
            min={1}
            max={10}
            error={err.polls}
            errorText={t('noise.pollsErr')}
            testId="bulk-noise-polls"
          />
          <ValueChoiceField
            label={t('noise.minS')}
            value={form.minS}
            onChange={(v) => setForm({ ...form, minS: v })}
            min={0}
            max={3600}
            error={err.minS}
            errorText={t('noise.minSErr')}
            testId="bulk-noise-min-s"
          />
          <p className="m-0 text-xs text-ink-subtle sm:col-span-2">
            {body ? t('noiseOv.bulk.hint') : t('noiseOv.bulk.pickOne')}
          </p>
          <ErrorBox error={d.shownError} />
        </div>
      )}
    </Modal>
  );
}
