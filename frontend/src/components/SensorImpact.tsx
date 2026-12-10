// [1.3] Sensor impact on the device status: tag, form field and bulk "Set impact…" dialog.
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { qk } from '../api/endpoints';
import { SENSOR_IMPACTS, type SensorImpact } from '../api/types';
import { OptionCard, RADIO } from './kit';
import {
  DialogProgress,
  DialogProgressFooter,
  useConfirmed,
  useOperationDialog,
} from './operations/OperationDialog';
import { Button, cx, ErrorBox, FieldGroup, Modal, TAG, TAG_TONE } from './ui';

const DOT: Record<SensorImpact, string> = {
  critical: 'bg-status-down',
  warning: 'bg-status-warning',
  none: 'bg-status-unknown',
};

/** Small tag next to a sensor name; critical is the default and stays unmarked. */
export function ImpactTag({ impact }: { impact: SensorImpact | undefined }) {
  const { t } = useTranslation();
  if (!impact || impact === 'critical') return null;
  return (
    <span
      data-testid="impact-tag"
      title={t('impact.tagTitle', { impact: t(`impact.option.${impact}`) })}
      className={cx(TAG, 'ms-1.5', impact === 'warning' ? TAG_TONE.warning : TAG_TONE.neutral)}
    >
      {t(`impact.tag.${impact}`)}
    </span>
  );
}

/** Radio group Critical / Warning / None with a one-line hint. */
export function ImpactField({
  value,
  onChange,
  name = 'impact',
}: {
  value: SensorImpact;
  onChange: (v: SensorImpact) => void;
  name?: string;
}) {
  const { t } = useTranslation();
  return (
    <FieldGroup
      label={t('impact.label')}
      hint={t(`impact.hint.${value}`)}
      help="help.sensor.impact"
    >
      <div className="flex flex-wrap gap-x-4 gap-y-1.5" data-testid="impact-field">
        {SENSOR_IMPACTS.map((v) => (
          <label key={v} className="inline-flex cursor-pointer items-center gap-1.5 text-sm">
            <input
              type="radio"
              name={name}
              value={v}
              checked={value === v}
              onChange={() => onChange(v)}
              className={RADIO}
            />
            <span className={cx('h-2.5 w-2.5 rounded-full', DOT[v])} aria-hidden="true" />
            <span>{t(`impact.option.${v}`)}</span>
          </label>
        ))}
      </div>
    </FieldGroup>
  );
}

/** Bulk dialog: the `sensors.bulk_impact` operation for the selected sensors (live progress). */
export function BulkImpactModal({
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
  const [impact, setImpact] = useState<SensorImpact>('warning');
  // [ops] the count the user confirmed stays in the title while the operation runs
  const [sensorIds, freeze] = useConfirmed(open, currentIds);
  // [ops] one sensors.bulk_impact operation (no ceiling); the old onSuccess runs at its finish
  const d = useOperationDialog(open, () => {
    void qc.invalidateQueries({ queryKey: ['sensors'] });
    void qc.invalidateQueries({ queryKey: qk.tree });
    if (deviceId !== undefined) void qc.invalidateQueries({ queryKey: qk.device(deviceId) });
    onDone?.();
  });
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t('impact.bulkTitle', { count: sensorIds.length })}
      testId="bulk-impact"
      footer={
        d.op ? (
          <DialogProgressFooter onClose={onClose} />
        ) : (
          <>
            <Button onClick={onClose}>{t('common.cancel')}</Button>
            <Button
              variant="primary"
              busy={d.pending}
              disabled={!sensorIds.length}
              onClick={() => {
                freeze();
                d.run('sensors.bulk_impact', { sensor_ids: currentIds, impact: impact });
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
          resultText={(op) => t('impact.bulkDone', { count: op.counters.updated ?? 0 })}
        />
      ) : (
        // prototype impact sheet: the three options as cards with their hints
        <div className="grid gap-2.5" role="radiogroup" aria-label={t('impact.label')}>
          <p className="m-0 text-[14.5px] text-ink-muted">{t('impact.label')}</p>
          {SENSOR_IMPACTS.map((v) => (
            <OptionCard
              key={v}
              name="bulk-impact"
              value={v}
              checked={impact === v}
              onChange={(x) => setImpact(x as SensorImpact)}
              title={t(`impact.option.${v}`)}
              hint={t(`impact.hint.${v}`)}
            />
          ))}
          <ErrorBox error={d.shownError} />
        </div>
      )}
    </Modal>
  );
}
