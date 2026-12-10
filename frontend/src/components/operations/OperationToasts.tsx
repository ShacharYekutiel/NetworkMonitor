// [ops] Completion toasts (architecture § 18.8), mounted once in the layout. A live finish (a frame
// moved the id from queued / running to a terminal state; never a refetch) toasts per
// `operations.toast`, except on the operation's own screen (its route, or its dialog while open)
// unless `operations.toast_own_screen`. A finish shown by its own screen is marked seen. Finishes
// that do not toast are announced by the top-bar button's live region instead (toasts announce
// themselves), so a screen reader hears every finish once.
import { useEffect, useRef } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import { opsApi, type Operation } from '../../api/operations';
import {
  afterOwnStarts,
  announceOperation,
  isOwnScreenDialog,
  useMarkSeen,
  useOperationFinished,
  useOperationsToastOwnScreenPref,
  useOperationsToastPref,
} from '../../hooks/operations';
import {
  fileUntilText,
  finishText,
  isOnOwnScreen,
  resultRoute,
  toastAllowed,
  toastTone,
} from '../../lib/operations';
import { useToast } from '../toast';

/** Finishes arriving within this window are shown together (a burst toasts once). */
export const TOAST_MERGE_MS = 600;
/** More finishes than this in one window become one "N operations finished" toast. */
export const TOAST_MAX_SINGLE = 3;

/** Starts the browser download of an export file (same-origin link, session cookie). */
export function downloadOperationFile(op: Operation): void {
  const a = document.createElement('a');
  a.href = opsApi.fileUrl(op.id);
  if (op.file) a.download = op.file.name;
  a.rel = 'noopener';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

export function OperationToasts() {
  const { t } = useTranslation();
  const toast = useToast();
  const navigate = useNavigate();
  const location = useLocation();
  const [pref] = useOperationsToastPref();
  const [onOwn] = useOperationsToastOwnScreenPref();
  const markSeen = useMarkSeen();

  // the latest values for the frame handler (it is registered once)
  const ctx = useRef({ t, toast, navigate, location, pref, onOwn, markSeen });
  ctx.current = { t, toast, navigate, location, pref, onOwn, markSeen };

  const pending = useRef<Operation[]>([]);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  const flush = () => {
    timer.current = null;
    const c = ctx.current;
    const ops = pending.current;
    pending.current = [];
    if (ops.length > TOAST_MAX_SINGLE) {
      const bad = ops.some((o) => o.state === 'failed' || o.state === 'interrupted');
      c.toast.push(bad ? 'error' : 'info', c.t('operations.finishedMany', { count: ops.length }), {
        label: c.t('operations.showAll'),
        onClick: () => c.navigate('/operations'),
      });
      return;
    }
    for (const op of ops) {
      const route = resultRoute(op);
      const action =
        op.file?.state === 'ready'
          ? { label: c.t('operations.download'), onClick: () => downloadOperationFile(op) }
          : route
            ? { label: c.t('operations.open'), onClick: () => c.navigate(route) }
            : undefined;
      // a ready export says until when it can be downloaded (backlog-1.9.1 § 6)
      const until = op.file?.state === 'ready' ? fileUntilText(c.t, op.file) : null;
      const text = finishText(c.t, op);
      c.toast.push(
        toastTone(op.state),
        until ? c.t('operations.finishWithFile', { text, until }) : text,
        action,
      );
    }
  };

  // a finish frame can beat the own dialog's start response (or its first render): the decision
  // waits for own-screen starts in flight, which hold their id before they settle (§ 18.8)
  const decide = (op: Operation) => {
    const c = ctx.current;
    const dialog = isOwnScreenDialog(op.id);
    const route = isOnOwnScreen(op, c.location.pathname, c.location.search);
    const own = dialog || route;
    // the screen that shows the result marks it seen (a dialog does it itself: OperationProgress)
    if (route && !dialog && !op.seen) c.markSeen.mutate({ ids: [op.id] });
    const show = toastAllowed(c.pref, op.state) && (!own || c.onOwn);
    if (!show) {
      // not toasted: the live region says it (merged), unless its own screen shows it
      if (!own) announceOperation(finishText(c.t, op));
      return;
    }
    pending.current.push(op);
    if (!timer.current) timer.current = setTimeout(flush, TOAST_MERGE_MS);
  };
  useOperationFinished((op) => afterOwnStarts(() => decide(op)));

  return null;
}
