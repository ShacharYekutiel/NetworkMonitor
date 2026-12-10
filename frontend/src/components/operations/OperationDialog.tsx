// [ops] The dialogs whose action became an operation (architecture § 18.8): one `request_id` per
// confirm (kept for a retry of the same confirm, new when the dialog opens again), the started
// operation, and the old onSuccess work run once when it finishes — through the dialog's
// progress body while it is open, or through the live frame after "Continue in background"
// closed it (the dialog component stays mounted while the screen is open).
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import {
  isActiveState,
  newRequestId,
  type Operation,
  type OperationStartResult,
  type StartableKind,
} from '../../api/operations';
import { useOperation, useOperationFinished, useStartOperation } from '../../hooks/operations';
import { operationErrorMessage } from '../../lib/operations';
import { Button } from '../ui';
import { OperationCounters, OperationProgress, OperationWarnings } from './OperationProgress';

export function useOperationDialog(open: boolean, onFinished?: (op: Operation) => void) {
  const { t } = useTranslation();
  // own screen: a finish that beats the start response or the first render does not toast
  const start = useStartOperation({ ownScreen: true });
  const [op, setOp] = useState<Operation | null>(null);
  const requestId = useRef(newRequestId());
  const waiting = useRef(new Set<number>());
  const cb = useRef(onFinished);
  cb.current = onFinished;

  const { releaseOwn } = start;
  useEffect(() => {
    // closed: the dialog no longer shows its operations (their finish toasts again)
    if (!open) {
      releaseOwn();
      return;
    }
    setOp(null);
    start.reset();
    requestId.current = newRequestId();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per opening
  }, [open]);

  /** Runs the finish work once per started operation (dialog body or live frame). */
  const finish = useCallback((o: Operation) => {
    if (!waiting.current.delete(o.id)) return;
    cb.current?.(o);
  }, []);
  useOperationFinished(finish);

  const run = (
    kind: StartableKind,
    params: Record<string, unknown>,
    onStarted?: (r: OperationStartResult) => void,
  ) =>
    start.mutate(
      { kind, request_id: requestId.current, params },
      {
        onSuccess: (r) => {
          // this confirm is done: the next one is new work (a failed start keeps its id for a retry)
          requestId.current = newRequestId();
          waiting.current.add(r.operation.id);
          setOp(r.operation);
          onStarted?.(r);
        },
      },
    );

  // the live state (operation.update frames patch the detail query)
  const live = useOperation(op?.id).data;
  const current = op && live && live.id === op.id ? live : op;
  const finished = !!current && !isActiveState(current.state);
  // the start's refusal in words ([ops] codes such as too_many_operations / export_space included)
  const shownError = start.error ? new Error(operationErrorMessage(t, start.error)) : null;
  return {
    op: current,
    run,
    finish,
    finished,
    pending: start.isPending,
    error: start.error,
    shownError,
  };
}

/** The dialog body once the operation started: live progress, "Continue in background". */
export function DialogProgress({
  dialog,
  onClose,
  resultText,
}: {
  dialog: ReturnType<typeof useOperationDialog>;
  onClose: () => void;
  resultText?: (op: Operation) => ReactNode;
}) {
  if (!dialog.op) return null;
  return (
    <>
      <OperationProgress
        id={dialog.op.id}
        initial={dialog.op}
        showTitle={false}
        onBackground={onClose}
        onFinished={dialog.finish}
        onNavigate={onClose}
        // the old success text only when work was done; otherwise the state and the counters
        resultText={
          resultText &&
          ((op) =>
            op.state === 'succeeded' || op.state === 'partial' ? (
              resultText(op)
            ) : (
              <OperationCounters op={op} />
            ))
        }
      />
      {/* [ops] x [infra-S7] the warnings of the finished work, in the dialog that started it */}
      {dialog.finished && <OperationWarnings op={dialog.op} />}
    </>
  );
}

/** The footer once the operation started: Close (while it runs, the same as "Continue in background"). */
export function DialogProgressFooter({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  return (
    <Button onClick={onClose} data-testid="op-dialog-close">
      {t('common.close')}
    </Button>
  );
}

/**
 * The value the user confirmed, kept while the dialog shows the operation (the screen's data
 * refetches under it: deleted sensors leave the selection). `freeze()` at the confirm; a new
 * opening forgets it.
 */
export function useConfirmed<T>(open: boolean, current: T): [T, () => void] {
  const [kept, setKept] = useState<{ v: T } | null>(null);
  useEffect(() => {
    if (open) setKept(null);
  }, [open]);
  return [kept ? kept.v : current, () => setKept({ v: current })];
}
