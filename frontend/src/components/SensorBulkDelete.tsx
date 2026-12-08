// Bulk "Delete" of the sensor bulk bar ([ops] the sensors.bulk_delete operation) after a confirmation that
// names every sensor and says their history goes with them (as the single delete does).
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { qk } from '../api/endpoints';
import type { Sensor } from '../api/types';
import {
  DialogProgress,
  DialogProgressFooter,
  useConfirmed,
  useOperationDialog,
} from './operations/OperationDialog';
import { Button, ErrorBox, Modal } from './ui';

export function BulkDeleteModal({
  open,
  onClose,
  sensors: current,
  deviceId,
  onDone,
}: {
  open: boolean;
  onClose: () => void;
  sensors: Pick<Sensor, 'id' | 'name'>[];
  deviceId?: number;
  onDone?: () => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  // [ops] the sensors the user confirmed: the list refetches while the operation runs (the deleted
  // ones leave it), the dialog keeps saying what was asked
  const [sensors, freeze] = useConfirmed(open, current);
  const count = sensors.length;
  // [ops] one sensors.bulk_delete operation; the old onSuccess runs at its finish
  const d = useOperationDialog(open, () => {
    for (const s of sensors) qc.removeQueries({ queryKey: qk.sensor(s.id) });
    void qc.invalidateQueries({ queryKey: ['sensors'] });
    void qc.invalidateQueries({ queryKey: qk.tree });
    void qc.invalidateQueries({ queryKey: qk.dashboard });
    if (deviceId !== undefined) void qc.invalidateQueries({ queryKey: qk.device(deviceId) });
    onDone?.();
  });
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t('sensorBulk.deleteTitle', { count })}
      testId="bulk-delete"
      footer={
        d.op ? (
          <DialogProgressFooter onClose={onClose} />
        ) : (
          <>
            <Button onClick={onClose}>{t('common.cancel')}</Button>
            <Button
              variant="danger"
              busy={d.pending}
              disabled={!count}
              onClick={() => {
                freeze();
                d.run('sensors.bulk_delete', { sensor_ids: current.map((s) => s.id) });
              }}
              data-testid="bulk-delete-confirm"
            >
              {t('sensorBulk.deleteButton', { count })}
            </Button>
          </>
        )
      }
    >
      {d.op ? (
        <DialogProgress
          dialog={d}
          onClose={onClose}
          resultText={(op) => t('sensorBulk.deleted', { count: op.counters.deleted ?? 0 })}
        />
      ) : (
        <div className="grid gap-3">
          <p className="m-0 text-[14.5px]">{t('sensorBulk.deleteConfirm', { count })}</p>
          <ul
            aria-label={t('sensorBulk.listLabel')}
            data-testid="bulk-delete-list"
            // a long selection scrolls inside the sheet
            className="m-0 grid max-h-[min(40vh,320px)] list-none gap-px overflow-y-auto rounded-lg bg-chip p-1.5"
          >
            {sensors.map((s) => (
              <li
                key={s.id}
                dir="auto"
                title={s.name}
                className="truncate rounded-[8px] px-2.5 py-1.5 text-[14px] font-medium"
              >
                {s.name}
              </li>
            ))}
          </ul>
          <ErrorBox error={d.shownError} />
        </div>
      )}
    </Modal>
  );
}
