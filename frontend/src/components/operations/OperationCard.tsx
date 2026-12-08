// [ops] One operation in the panel (architecture § 18.8): running cards with the bar, Cancel and
// Open (the live screen); finished cards with the state, counters, error, failures, Open result /
// Download, Run again and Dismiss.
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { isActiveState, type Operation } from '../../api/operations';
import { useDismissOperations, useRerunOperation } from '../../hooks/operations';
import { formatDateTime, formatRelative } from '../../lib/format';
import {
  operationErrorMessage,
  operationTitle,
  resultRoute,
  stoppedText,
  targetLine,
} from '../../lib/operations';
import { RefreshIcon, XIcon } from '../icons';
import { Button, buttonClass, cx, TAG, TAG_TONE } from '../ui';
import {
  OperationBar,
  OperationCancelButton,
  OperationCounters,
  OperationError,
  OperationWarnings,
  OperationFailuresLink,
  OperationProgressLine,
  OperationResultActions,
  OperationStateBadge,
  useNow,
} from './OperationProgress';

/**
 * The actions of one operation (panel card, history detail): while it runs Cancel and Open (the
 * live screen); finished Open result / Download and Run again. `dismiss` adds the Dismiss button
 * (the card has its own × instead).
 */
export function OperationActions({
  op,
  onNavigate,
  dismiss = false,
  size = 'sm',
}: {
  op: Operation;
  onNavigate?: () => void;
  dismiss?: boolean;
  size?: 'sm' | 'md';
}) {
  const { t } = useTranslation();
  const rerun = useRerunOperation();
  const dismissM = useDismissOperations();
  const active = isActiveState(op.state);
  const liveRoute = active ? resultRoute(op) : null;
  const error = rerun.error ?? dismissM.error;
  return (
    <div className="grid gap-1.5">
      <div className="flex flex-wrap items-center gap-2">
        {active ? (
          <>
            <OperationCancelButton op={op} size={size} />
            {liveRoute && (
              <Link
                to={liveRoute}
                onClick={onNavigate}
                className={buttonClass('secondary', size)}
                data-testid="op-open-live"
              >
                {t('operations.open')}
              </Link>
            )}
          </>
        ) : (
          <>
            <OperationResultActions op={op} onNavigate={onNavigate} size={size} />
            {op.rerun && (
              <Button
                size={size}
                busy={rerun.isPending}
                onClick={() => rerun.mutate(op.id)}
                data-testid="op-rerun"
              >
                <RefreshIcon size={14} className="shrink-0" />
                {t('operations.rerun')}
              </Button>
            )}
            {dismiss && !op.dismissed && (
              <Button
                size={size}
                variant="ghost"
                busy={dismissM.isPending}
                onClick={() => dismissM.mutate({ ids: [op.id] })}
                data-testid="op-dismiss-action"
              >
                {t('operations.dismiss')}
              </Button>
            )}
          </>
        )}
      </div>
      {error && (
        <p role="alert" className="m-0 text-[13px] text-status-down">
          {operationErrorMessage(t, error)}
        </p>
      )}
    </div>
  );
}

export function OperationCard({
  op,
  fresh = false,
  onNavigate,
}: {
  op: Operation;
  /** finished and new when the panel opened (marked until it closes) */
  fresh?: boolean;
  /** a link in the card was followed (the panel closes) */
  onNavigate?: () => void;
}) {
  const { t } = useTranslation();
  const active = isActiveState(op.state);
  const title = operationTitle(t, op);
  const target = targetLine(t, op);
  const dismiss = useDismissOperations();
  const stopped = stoppedText(t, op);
  // the relative finish time stays current while the panel is open
  const now = useNow(!active, 30_000);

  return (
    <article
      aria-label={title}
      className={cx(
        'grid gap-2 rounded-lg bg-surface px-4 py-3 shadow-card',
        !active && fresh && 'ring-1 ring-inset ring-line-strong',
      )}
      data-testid="op-card"
      data-op-id={op.id}
      data-op-state={op.state}
      data-fresh={fresh || undefined}
    >
      <div className="flex items-start gap-2">
        <div className="grid min-w-0 flex-1 gap-0.5">
          <b className="break-words text-[14.5px] font-semibold leading-snug" dir="auto">
            {title}
          </b>
          {target && (
            <span className="truncate text-[13px] text-ink-muted" dir="auto">
              {target}
            </span>
          )}
        </div>
        {op.origin === 'schedule' && (
          <span className={cx(TAG, TAG_TONE.neutral, 'mt-0.5 shrink-0')}>
            {t('operations.scheduledTag')}
          </span>
        )}
        {!active && (
          <button
            type="button"
            className="-me-1.5 -mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-ink-muted hover:bg-chip hover:text-ink"
            aria-label={t('operations.dismissOne', { title })}
            title={t('operations.dismiss')}
            onClick={() => dismiss.mutate({ ids: [op.id] })}
            data-testid="op-dismiss"
          >
            <XIcon size={15} strokeWidth={2} />
          </button>
        )}
      </div>

      {active ? (
        <>
          <OperationBar op={op} label={title} />
          <OperationProgressLine op={op} />
          <OperationCounters op={op} />
          <OperationActions op={op} onNavigate={onNavigate} />
        </>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <OperationStateBadge state={op.state} />
            {op.finished_at && (
              <time
                dateTime={op.finished_at}
                title={formatDateTime(op.finished_at)}
                className="text-[13px] text-ink-muted"
              >
                {formatRelative(op.finished_at, now)}
              </time>
            )}
          </div>
          <OperationCounters op={op} />
          {stopped && <p className="m-0 text-[13px] text-ink">{stopped}</p>}
          <OperationError op={op} />
          <OperationWarnings op={op} />
          <OperationFailuresLink op={op} onNavigate={onNavigate} />
          <OperationActions op={op} onNavigate={onNavigate} />
          {dismiss.isError && (
            <p role="alert" className="m-0 text-[13px] text-status-down">
              {operationErrorMessage(t, dismiss.error)}
            </p>
          )}
        </>
      )}
    </article>
  );
}
