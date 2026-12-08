// [severity] Bulk "Set severity…" of the sensor bulk bar ([ops] the sensors.bulk_severity operation) with the
// two overrides, each "Leave unchanged", "Automatic" (clears it) or a level.
import { useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { qk } from '../../api/endpoints';
import type { BulkSeverityInput } from '../../api/severity';
import {
  DialogProgress,
  DialogProgressFooter,
  useConfirmed,
  useOperationDialog,
} from '../operations/OperationDialog';
import { Button, ErrorBox, Field, Modal } from '../ui';
import { SeveritySelect, type SeverityChoice } from './Severity';

export function BulkSeverityModal({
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
  const [down, setDown] = useState<SeverityChoice>('keep');
  const [warning, setWarning] = useState<SeverityChoice>('keep');
  // [ops] the count the user confirmed stays in the title while the operation runs
  const [sensorIds, freeze] = useConfirmed(open, currentIds);
  const count = sensorIds.length;
  const body: BulkSeverityInput = { sensor_ids: sensorIds };
  if (down !== 'keep') body.severity_down = down || null;
  if (warning !== 'keep') body.severity_warning = warning || null;
  const nothing = down === 'keep' && warning === 'keep';
  // [ops] one sensors.bulk_severity operation; the old onSuccess runs at its finish
  const d = useOperationDialog(open, () => {
    void qc.invalidateQueries({ queryKey: ['sensors'] });
    void qc.invalidateQueries({ queryKey: ['sensor'] });
    void qc.invalidateQueries({ queryKey: qk.dashboard });
    if (deviceId !== undefined) void qc.invalidateQueries({ queryKey: qk.device(deviceId) });
    onDone?.();
  });
  useEffect(() => {
    if (!open) return;
    setDown('keep');
    setWarning('keep');
  }, [open]);
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t('severity.bulk.title', { count })}
      testId="bulk-severity"
      footer={
        d.op ? (
          <DialogProgressFooter onClose={onClose} />
        ) : (
          <>
            <Button onClick={onClose}>{t('common.cancel')}</Button>
            <Button
              variant="primary"
              busy={d.pending}
              disabled={nothing || !count}
              onClick={() => {
                freeze();
                d.run('sensors.bulk_severity', { ...body });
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
          resultText={(op) => t('severity.bulk.done', { count: op.counters.updated ?? 0 })}
        />
      ) : (
        <div className="grid gap-3">
          <Field label={t('severity.whenDown')}>
            <SeveritySelect
              testId="bulk-severity-down"
              value={down}
              onChange={setDown}
              automatic={t('severity.automatic')}
              allowKeep
            />
          </Field>
          <Field label={t('severity.whenWarning')}>
            <SeveritySelect
              testId="bulk-severity-warning"
              value={warning}
              onChange={setWarning}
              automatic={t('severity.automatic')}
              allowKeep
            />
          </Field>
          <p className="m-0 text-xs text-ink-subtle">
            {nothing ? t('severity.bulk.pickOne') : t('severity.overrideHint')}
          </p>
          <ErrorBox error={d.shownError} />
        </div>
      )}
    </Modal>
  );
}
