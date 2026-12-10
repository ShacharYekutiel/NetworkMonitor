// [ops] The reusable progress body of one operation (architecture § 18.8): the bar, "120 of 254
// sensors", elapsed time, the counters, Cancel, "Continue in background", and at the end the
// state, the result text, the failures summary with "Details" and Open / Download. Used by the
// dialogs whose action became an operation (frontend-2) and, piece by piece, by OperationCard.
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { opsApi, isActiveState, type Operation, type OperationState } from '../../api/operations';
import {
  useCancelOperation,
  useMarkSeen,
  useOperation,
  useOwnScreen,
} from '../../hooks/operations';
import {
  formatDateTime,
  formatDuration,
  formatNumber,
  formatRelative,
  formatValue,
} from '../../lib/format';
import { useInfraT } from '../../i18n/infra';
import { moveWarningsOf, moveWarningsTotal, moveWarningText } from '../../lib/moveWarnings';
import {
  confirmsCancel,
  counterParts,
  elapsedSeconds,
  fileShownState,
  operationErrorMessage,
  operationTitle,
  progressPct,
  progressText,
  resultRoute,
  stateLabel,
  stoppedText,
  targetLine,
} from '../../lib/operations';
import { AlertIcon, BanIcon, CheckIcon, ClockIcon, DownloadIcon, StopIcon, XIcon } from '../icons';
import { Button, buttonClass, ConfirmDialog, cx, Spinner } from '../ui';

// --- pieces -------------------------------------------------------------------------------------

/** Ticks every second while `active` (elapsed time). */
export function useNow(active: boolean, ms = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const h = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(h);
  }, [active, ms]);
  return now;
}

/**
 * The progress bar: fills from the inline start; indeterminate (a pulsing stripe, static with
 * reduced motion) when the total is unknown. `role="progressbar"` with the exact values.
 */
export function OperationBar({
  op,
  label,
  className,
}: {
  op: Operation;
  label: string;
  className?: string;
}) {
  const { t } = useTranslation();
  const pct = progressPct(op);
  const done = !isActiveState(op.state);
  const tone =
    op.state === 'failed' || op.state === 'interrupted'
      ? 'bg-status-down'
      : op.state === 'partial'
        ? 'bg-status-warning'
        : op.state === 'succeeded'
          ? 'bg-status-up'
          : op.state === 'cancelled'
            ? 'bg-ink-subtle'
            : 'bg-accent';
  const fill = done && op.state === 'succeeded' ? 100 : pct;
  const indeterminate = fill === null && !done;
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={op.progress.total ?? undefined}
      aria-valuenow={
        op.progress.total !== null ? Math.min(op.progress.done, op.progress.total) : undefined
      }
      aria-valuetext={progressText(t, op) || undefined}
      aria-busy={!done || undefined}
      className={cx('relative h-1.5 w-full overflow-hidden rounded-full bg-chip', className)}
      data-testid="op-bar"
    >
      {indeterminate ? (
        <span
          aria-hidden="true"
          className={cx(
            'absolute inset-y-0 start-0 w-2/5 rounded-full motion-safe:animate-pulse',
            tone,
          )}
        />
      ) : (
        <span
          aria-hidden="true"
          className={cx(
            'absolute inset-y-0 start-0 rounded-full transition-[width] duration-500 ease-premium motion-reduce:transition-none',
            tone,
          )}
          style={{ width: `${fill ?? (done ? 100 : 0)}%` }}
        />
      )}
    </div>
  );
}

const STATE_ICON: Record<OperationState, typeof CheckIcon> = {
  queued: ClockIcon,
  running: ClockIcon,
  succeeded: CheckIcon,
  partial: AlertIcon,
  failed: XIcon,
  cancelled: BanIcon,
  interrupted: StopIcon,
};
const STATE_TONE: Record<OperationState, string> = {
  queued: 'text-ink-muted',
  running: 'text-accent-ink',
  succeeded: 'text-status-up',
  partial: 'text-status-warning',
  failed: 'text-status-down',
  cancelled: 'text-ink-muted',
  interrupted: 'text-status-down',
};

/** State icon + word (status is never shown by colour alone). */
export function OperationStateBadge({
  state,
  className,
}: {
  state: OperationState;
  className?: string;
}) {
  const { t } = useTranslation();
  const Icon = STATE_ICON[state];
  return (
    <span
      className={cx(
        'inline-flex items-center gap-1.5 text-[13px] font-semibold',
        STATE_TONE[state],
        className,
      )}
      data-state={state}
    >
      <Icon size={14} strokeWidth={2.2} className="shrink-0" />
      {state === 'queued' ? t('operations.waiting') : stateLabel(t, state)}
    </span>
  );
}

/** "4 new · 12 found" with the problem counters in the down tone. */
export function OperationCounters({ op, className }: { op: Operation; className?: string }) {
  const { t } = useTranslation();
  const parts = counterParts(t, op);
  if (!parts.length) return null;
  return (
    <p className={cx('m-0 text-[13px] text-ink-muted', className)} data-testid="op-counters">
      {parts.map((p, i) => (
        <span key={p.key}>
          {i > 0 && <span aria-hidden="true"> · </span>}
          <span className={cx(p.bad && 'text-status-down')}>{p.text}</span>
        </span>
      ))}
    </p>
  );
}

/**
 * [ops] x [infra-S7] The warnings of a finished operation (tree.move, discovery.import: devices
 * whose site-name (vhost) checks will not send their credential), in the same words as the move
 * notice (lib/moveWarnings.ts); unknown codes show their sanitized message. Nothing when none.
 */
export function OperationWarnings({ op }: { op: Operation }) {
  const ti = useInfraT();
  const list = op.warnings ?? [];
  if (!list.length) return null;
  const vhost = moveWarningsOf(op);
  const text = moveWarningText(ti, vhost, moveWarningsTotal(op, vhost.length));
  const other = list.filter((w) => w.code !== 'vhost_credential_not_sent' && w.message);
  return (
    <div className="grid gap-0.5 text-[13px] text-status-warning" data-testid="op-warnings">
      {text && (
        <p dir="auto" className="m-0 break-words">
          {text}
        </p>
      )}
      {other.map((w, i) => (
        <p key={i} dir="auto" className="m-0 break-words">
          {w.message}
        </p>
      ))}
    </div>
  );
}

/** The error text (sanitized, often English device text): collapsed to two lines, expandable. */
export function OperationError({ op }: { op: Operation }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  if (!op.error) return null;
  const long = op.error.length > 140;
  return (
    <div className="grid gap-0.5 text-[13px]">
      <p
        dir="auto"
        className={cx('m-0 break-words text-status-down', !open && long && 'line-clamp-2')}
        data-testid="op-error"
      >
        {op.error}
      </p>
      {long && (
        <button
          type="button"
          className="justify-self-start text-xs font-medium text-accent-ink hover:underline"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          {open ? t('operations.errorLess') : t('operations.errorMore')}
        </button>
      )}
    </div>
  );
}

/** "4,210 failed — Details" (→ /operations/:id), with the stored-details note. */
export function OperationFailuresLink({
  op,
  onNavigate,
}: {
  op: Operation;
  onNavigate?: () => void;
}) {
  const { t } = useTranslation();
  if (op.failures_total <= 0) return null;
  return (
    <p className="m-0 text-[13px]">
      <span className="text-status-down">
        {t('operations.failuresCount', { count: op.failures_total })}
      </span>
      {' — '}
      <Link
        to={`/operations/${op.id}`}
        onClick={onNavigate}
        className="font-medium text-accent-ink hover:underline"
        data-testid="op-failures-link"
      >
        {t('operations.details')}
      </Link>
    </p>
  );
}

/**
 * An export file's availability (backlog-1.9.1 § 6): "Available until <date time> · in 23 hours"
 * while it is ready; "File expired" / "File removed" (no download) once it is not.
 */
export function OperationFileNote({ op, className }: { op: Operation; className?: string }) {
  const { t } = useTranslation();
  if (!op.file) return null;
  const shown = fileShownState(op.file);
  if (shown === 'expired' || shown === 'removed')
    return (
      <span
        className={cx('text-[13px] text-ink-muted', className)}
        data-testid="op-file-state"
        data-file-state={shown}
        title={t(shown === 'expired' ? 'operations.fileExpiredHint' : 'operations.fileRemovedHint')}
      >
        {t(shown === 'expired' ? 'operations.fileExpired' : 'operations.fileRemoved')}
      </span>
    );
  if (shown !== 'ready' || !op.file.expires_at) return null;
  const until = op.file.expires_at;
  return (
    <span
      className={cx('text-[13px] text-ink-muted', className)}
      data-testid="op-file-until"
      data-file-state="ready"
    >
      {t('operations.fileAvailableUntilLabel')}{' '}
      <time dateTime={until} dir="ltr" className="num">
        {formatDateTime(until)}
      </time>
      <span className="text-ink-subtle"> · {formatRelative(until)}</span>
    </span>
  );
}

/** Open result / "Result no longer kept" / Download / "File expired" (finished operations). */
export function OperationResultActions({
  op,
  onNavigate,
  size = 'sm',
}: {
  op: Operation;
  onNavigate?: () => void;
  size?: 'sm' | 'md';
}) {
  const { t } = useTranslation();
  const out: ReactNode[] = [];
  const route = resultRoute(op);
  if (op.file) {
    const shown = fileShownState(op.file);
    if (shown === 'ready')
      out.push(
        <a
          key="dl"
          href={opsApi.fileUrl(op.id)}
          download={op.file.name}
          className={buttonClass('secondary', size)}
          data-testid="op-download"
        >
          <DownloadIcon size={14} className="shrink-0" />
          <span className="min-w-0 truncate" dir="auto">
            {op.file.name}
          </span>
          {op.file.size !== null && (
            <span className="num shrink-0 text-ink-muted" dir="ltr">
              {formatValue(op.file.size, 'B')}
            </span>
          )}
        </a>,
      );
    if (shown !== 'building') out.push(<OperationFileNote key="file" op={op} />);
  }
  if (route && !isActiveState(op.state))
    out.push(
      <Link
        key="open"
        to={route}
        onClick={onNavigate}
        className={buttonClass('secondary', size)}
        data-testid="op-open"
      >
        {t('operations.openResult')}
      </Link>,
    );
  else if (op.result && !op.result.available && op.result.reason === 'gone')
    out.push(
      <span key="gone" className="text-[13px] text-ink-muted">
        {t('operations.resultGone')}
      </span>,
    );
  if (!out.length) return null;
  return <div className="flex flex-wrap items-center gap-2">{out}</div>;
}

/** Cancel (with a confirmation for the kinds that throw work away), then "Cancelling…". */
export function OperationCancelButton({ op, size = 'sm' }: { op: Operation; size?: 'sm' | 'md' }) {
  const { t } = useTranslation();
  const cancel = useCancelOperation();
  const [ask, setAsk] = useState(false);
  if (!isActiveState(op.state)) return null;
  if (op.cancel_requested)
    return (
      <Button size={size} disabled data-testid="op-cancelling">
        <Spinner className="h-3.5 w-3.5" />
        {t('operations.cancelling')}
      </Button>
    );
  if (!op.cancellable) return null;
  const go = () =>
    cancel.mutate(op.id, {
      onSettled: () => setAsk(false),
    });
  return (
    <>
      <Button
        size={size}
        variant="danger"
        busy={cancel.isPending && !ask}
        onClick={() => (confirmsCancel(op.kind) ? setAsk(true) : go())}
        data-testid="op-cancel"
      >
        {t('operations.cancel')}
      </Button>
      {cancel.isError && !ask && (
        <span role="alert" className="text-[13px] text-status-down">
          {operationErrorMessage(t, cancel.error)}
        </span>
      )}
      <ConfirmDialog
        open={ask}
        title={t('operations.cancelConfirmTitle')}
        message={t(`operations.cancelConfirm.${confirmKey(op)}`)}
        confirmLabel={t('operations.cancelConfirmGo')}
        onConfirm={go}
        onClose={() => {
          setAsk(false);
          cancel.reset();
        }}
        busy={cancel.isPending}
        error={cancel.error ? new Error(operationErrorMessage(t, cancel.error)) : undefined}
      />
    </>
  );
}

function confirmKey(op: Operation): string {
  if (op.kind.startsWith('export.')) return 'export';
  if (op.kind === 'discovery.scan') return 'scan';
  if (op.kind === 'tree.move') return 'move';
  if (op.kind === 'discovery.import') return 'import';
  return 'generic';
}

/** "120 of 254 hosts · 2 min" (the elapsed time ticks while it runs). */
export function OperationProgressLine({ op, className }: { op: Operation; className?: string }) {
  const { t } = useTranslation();
  const active = isActiveState(op.state);
  const now = useNow(active && op.state === 'running');
  const text = progressText(t, op);
  const secs = elapsedSeconds(op, now);
  return (
    <p
      className={cx(
        'm-0 flex flex-wrap items-baseline gap-x-2 text-[13px] text-ink-muted',
        className,
      )}
    >
      {op.state === 'queued' ? (
        <span>{t('operations.waiting')}</span>
      ) : (
        text && <span data-testid="op-progress-text">{text}</span>
      )}
      {op.state !== 'queued' && (op.started_at || !active) && (
        <span className="num" title={t('operations.elapsed')}>
          {secs < 60 ? t('operations.seconds', { count: secs }) : formatDuration(secs)}
        </span>
      )}
    </p>
  );
}

// --- the body -----------------------------------------------------------------------------------

export type OperationProgressProps = {
  /** the operation id (from `POST /api/operations` or an endpoint's `operation_id`) */
  id: number;
  /** the operation as the start response gave it: shown until the detail query answers */
  initial?: Operation;
  /** show the title and the target line (a dialog that has its own title passes false) */
  showTitle?: boolean;
  /**
   * "Continue in background" while it runs: the dialog closes, the panel and the toast take over.
   * Omit to hide the button.
   */
  onBackground?: () => void;
  /** called once when the operation is (or becomes) finished: run the old onSuccess work here */
  onFinished?: (op: Operation) => void;
  /** the text shown at the end (what the old toast said); default: the counters line */
  resultText?: (op: Operation) => ReactNode;
  /** a link inside the body was followed (close the dialog) */
  onNavigate?: () => void;
  /**
   * register as the operation's own screen while mounted (no completion toast; the finish is
   * marked seen here). Default true.
   */
  ownScreen?: boolean;
  className?: string;
};

/**
 * The progress body (architecture § 18.8 "Screens whose actions became operations"). Live through
 * `operation.update`; works for every kind. The dialog keeps its own footer (Close) and passes
 * `onBackground` for "Continue in background".
 */
export function OperationProgress({
  id,
  initial,
  showTitle = true,
  onBackground,
  onFinished,
  resultText,
  onNavigate,
  ownScreen = true,
  className,
}: OperationProgressProps) {
  const { t } = useTranslation();
  const q = useOperation(id);
  const op = q.data ?? (initial && initial.id === id ? initial : undefined);
  useOwnScreen(ownScreen ? id : null);
  const markSeen = useMarkSeen();
  const finishedOnce = useRef<number | null>(null);
  const onFinishedRef = useRef(onFinished);
  onFinishedRef.current = onFinished;
  const finished = !!op && !isActiveState(op.state);

  useEffect(() => {
    if (!op || !finished || finishedOnce.current === op.id) return;
    finishedOnce.current = op.id;
    onFinishedRef.current?.(op);
    // the dialog shows the result itself: this finish is seen
    if (ownScreen && !op.seen) markSeen.mutate({ ids: [op.id] });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per finish
  }, [finished, op?.id]);

  if (!op) {
    if (q.isError)
      return (
        <div role="alert" className={cx('grid gap-2 text-[14px]', className)}>
          <span className="text-status-down">{operationErrorMessage(t, q.error)}</span>
          <Button size="sm" className="justify-self-start" onClick={() => void q.refetch()}>
            {t('common.retry')}
          </Button>
        </div>
      );
    return (
      <div className={cx('flex items-center gap-2 text-[14px] text-ink-muted', className)}>
        <Spinner className="h-4 w-4" /> {t('common.loading')}
      </div>
    );
  }

  const title = operationTitle(t, op);
  const target = targetLine(t, op);
  const stopped = stoppedText(t, op);
  return (
    <div className={cx('grid gap-3', className)} data-testid="op-progress" data-op-state={op.state}>
      {showTitle && (
        <div className="grid gap-0.5">
          <b className="text-[15px] font-semibold" dir="auto">
            {title}
          </b>
          {target && (
            <span className="text-[13px] text-ink-muted" dir="auto">
              {target}
            </span>
          )}
        </div>
      )}
      <div className="grid gap-1.5">
        <div className="flex items-center justify-between gap-3">
          <OperationStateBadge state={op.state} />
          {op.progress.total !== null && op.progress.total > 0 && (
            <span className="num text-[13px] text-ink-muted" dir="ltr">
              {formatNumber(Math.round(progressPct(op) ?? 0), 0)}%
            </span>
          )}
        </div>
        <OperationBar op={op} label={title} />
        <OperationProgressLine op={op} />
      </div>
      {finished && resultText ? (
        <div className="text-[14px]">{resultText(op)}</div>
      ) : (
        <OperationCounters op={op} />
      )}
      {stopped && <p className="m-0 text-[13px] text-ink">{stopped}</p>}
      <OperationError op={op} />
      <OperationFailuresLink op={op} onNavigate={onNavigate} />
      <div className="flex flex-wrap items-center gap-2">
        <OperationCancelButton op={op} />
        {!finished && onBackground && (
          <Button size="sm" onClick={onBackground} data-testid="op-background">
            {t('operations.continueInBackground')}
          </Button>
        )}
        {finished && <OperationResultActions op={op} onNavigate={onNavigate} />}
      </div>
      {!finished && onBackground && (
        <p className="m-0 text-xs text-ink-subtle">{t('operations.backgroundHint')}</p>
      )}
    </div>
  );
}
