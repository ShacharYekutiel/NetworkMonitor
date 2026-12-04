// [dash-D1] D1-F9: someone else saved the dashboard while it was being edited (409
// dashboard_changed): reload theirs, save mine as a copy, or overwrite — the last one confirmed,
// naming who changed it and when.
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { ConflictInfo } from '../../pages/dash/editorState';
import { useInfraT } from '../../i18n/infra';
import { Button, ConfirmDialog, Modal } from '../ui';

export function ConflictDialog({
  info,
  busy,
  onReload,
  onCopy,
  onOverwrite,
}: {
  info: ConflictInfo | null;
  busy?: boolean;
  onReload: () => void;
  onCopy: () => void;
  onOverwrite: () => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const [confirm, setConfirm] = useState(false);
  if (!info) return null;
  const name = info.updated_by_name || ti('dash.conflict.someone');
  const at = Date.parse(info.updated_at);
  const time = Number.isNaN(at)
    ? '—'
    : new Date(at).toLocaleString(i18n.language === 'he' ? 'he-IL' : 'en-GB', {
        dateStyle: 'short',
        timeStyle: 'short',
      });
  return (
    <>
      <Modal
        open={!confirm}
        title={ti('dash.conflict.title')}
        onClose={onReload}
        testId="conflict-dialog"
        footer={
          <div className="flex flex-wrap justify-end gap-2">
            <Button onClick={onReload} disabled={busy} data-testid="conflict-reload">
              {ti('dash.conflict.reload')}
            </Button>
            <Button onClick={onCopy} disabled={busy} data-testid="conflict-copy">
              {ti('dash.conflict.copy')}
            </Button>
            <Button
              variant="danger"
              onClick={() => setConfirm(true)}
              disabled={busy}
              data-testid="conflict-overwrite"
            >
              {ti('dash.conflict.overwrite')}
            </Button>
          </div>
        }
      >
        <p className="m-0 text-sm">{ti('dash.conflict.body', { name, time })}</p>
      </Modal>
      <ConfirmDialog
        open={confirm}
        title={ti('dash.conflict.overwriteTitle')}
        message={ti('dash.conflict.overwriteBody', { name, time })}
        confirmLabel={ti('dash.conflict.overwrite')}
        busy={busy}
        onConfirm={() => {
          setConfirm(false);
          onOverwrite();
        }}
        onClose={() => setConfirm(false)}
      />
    </>
  );
}
