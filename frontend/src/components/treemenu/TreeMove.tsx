// [tree-move] Moving devices and groups between groups: the tree's multi-selection, native HTML5
// drag and drop, the "Move to…" group picker and the confirmation. Nothing moves before the user
// confirms; the server checks everything again (POST /api/tree/move, all or nothing).
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { endpoints, qk } from '../../api/endpoints';
import type { TreeGroup, TreeMoveEffect, TreeMoveSide } from '../../api/types';
import { isApiError } from '../../api/client';
import { useAuth } from '../../hooks/auth';
import { useTree } from '../../hooks/queries';
import { errorMessage } from '../../lib/errors';
import {
  dropCheck,
  indexForMove,
  moveBody,
  moveCounts,
  normalizeMove,
  pickerOptions,
  refKey,
  refName,
  type DropCheck,
  type MoveIndex,
  type MoveRef,
} from '../../lib/treeMove';
import { AlertIcon, FolderIcon, ServerIcon } from '../icons';
import { RADIO } from '../kit';
import {
  DialogProgress,
  DialogProgressFooter,
  useOperationDialog,
} from '../operations/OperationDialog';
import { operationErrorMessage } from '../../lib/operations';
import { Button, cx, Input, Modal, Spinner } from '../ui';
import { useMoveWarnings } from '../../hooks/moveWarnings';

/** The drag in progress (dragged in this window; other drags are ignored). */
export type TreeDrag = { refs: MoveRef[]; over: string | null; ok: boolean };

export type TreeMoveApi = {
  /** the user may move items (admins); otherwise no selection, drag or "Move to…" */
  canMove: boolean;
  selection: ReadonlySet<string>;
  anchor: string | null;
  setSelection: (sel: Set<string>, anchor: string | null) => void;
  clearSelection: () => void;
  drag: TreeDrag | null;
  /** a drag of tree items is in progress (up to date even before the next render) */
  dragging: () => boolean;
  beginDrag: (refs: MoveRef[], e: React.DragEvent<HTMLElement>) => void;
  endDrag: () => void;
  /** the drag is over `key` (a row or the top-level zone); returns whether a drop is allowed */
  dragOver: (key: string, target: number | null) => DropCheck;
  dragLeave: (key: string) => void;
  /** a drop: opens the confirmation */
  drop: (target: number | null) => void;
  /** "Move to…": the group picker, then the confirmation */
  openPicker: (refs: MoveRef[]) => void;
  /** the tree shows the target after a move (expands it and its ancestors) */
  setRevealer: (fn: ((groupIds: number[]) => void) | null) => void;
};

const Ctx = createContext<TreeMoveApi | null>(null);

export function useTreeMove(): TreeMoveApi | null {
  return useContext(Ctx);
}

type Step =
  { kind: 'pick'; refs: MoveRef[] } | { kind: 'confirm'; refs: MoveRef[]; target: number | null };

const MIME = 'application/x-netmon-tree';

/** "3 devices and 1 group" (Hebrew: "3 התקנים וקבוצה אחת"). */
export function describeItems(t: TFunction, refs: MoveRef[]): string {
  const { devices, groups } = moveCounts(refs);
  const parts = [
    devices ? t('treeMove.devices', { count: devices }) : '',
    groups ? t('treeMove.groups', { count: groups }) : '',
  ].filter(Boolean);
  if (parts.length < 2) return parts[0] ?? '';
  return t(/^\d/.test(parts[1]) ? 'treeMove.andNum' : 'treeMove.and', {
    a: parts[0],
    b: parts[1],
  });
}

function targetName(t: TFunction, ix: MoveIndex, target: number | null): string {
  return target === null
    ? t('treeMove.topLevelTarget')
    : (ix.groups.get(target)?.name ?? `#${target}`);
}

/** The move's error in words (a name clash names the group). */
function moveError(t: TFunction, e: unknown, ix: MoveIndex): string {
  if (isApiError(e) && e.code === 'conflict') {
    const gid = e.details?.find((d) => typeof d.group_id === 'number')?.group_id;
    if (gid !== undefined)
      return t('treeMove.errors.nameTaken', { name: ix.groups.get(gid)?.name ?? `#${gid}` });
  }
  if (isApiError(e) && e.code === 'validation_error')
    return `${t('treeMove.errors.changed')} ${errorMessage(t, e)}`;
  // [ops] the operation's own refusals (too_many_operations, …) in their words
  if (isApiError(e) && t(`operations.apiError.${e.code}`, { defaultValue: '' }))
    return operationErrorMessage(t, e);
  return errorMessage(t, e, { deviceName: (id) => ix.devices.get(id)?.device.name });
}

export function TreeMoveProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const tree = useTree();
  const qc = useQueryClient();
  const moveWarnings = useMoveWarnings(); // [infra-S7] NL-V 5, from the tree.move operation
  const [selection, setSel] = useState<ReadonlySet<string>>(() => new Set());
  const [anchor, setAnchor] = useState<string | null>(null);
  const [drag, setDragState] = useState<TreeDrag | null>(null);
  const [step, setStep] = useState<Step | null>(null);
  const revealer = useRef<((groupIds: number[]) => void) | null>(null);
  // The ref is the truth during a drag: a dragenter on the new row and the dragleave of the old
  // one arrive in the same tick, before React renders, so they must see each other's update.
  const dragRef = useRef<TreeDrag | null>(null);
  const setDrag = useCallback((next: TreeDrag | null) => {
    dragRef.current = next;
    setDragState(next);
  }, []);
  const canMove = isAdmin;

  const groups = tree.data?.groups;
  const ix = useMemo(() => indexForMove(groups ?? []), [groups]);
  const ixRef = useRef(ix);
  ixRef.current = ix;

  // Rows that no longer exist (deleted, or the user lost the role) leave the selection.
  useEffect(() => {
    if (!canMove) {
      if (selection.size) setSel(new Set());
      return;
    }
    const alive = [...selection].filter((k) =>
      k[0] === 'g' ? ix.groups.has(Number(k.slice(1))) : ix.devices.has(Number(k.slice(1))),
    );
    if (alive.length !== selection.size) setSel(new Set(alive));
  }, [ix, canMove, selection]);

  // Escape clears the selection (when no dialog or menu takes it first).
  useEffect(() => {
    if (!selection.size) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      if (document.querySelector('[role="dialog"][aria-modal="true"], [role="menu"]')) return;
      setSel(new Set());
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [selection.size]);

  const setSelection = useCallback((sel: Set<string>, a: string | null) => {
    setSel(sel);
    setAnchor(a);
  }, []);
  const clearSelection = useCallback(() => setSel(new Set()), []);

  const beginDrag = useCallback(
    (refs: MoveRef[], e: React.DragEvent<HTMLElement>) => {
      const items = normalizeMove(ixRef.current, refs);
      if (!canMove || !items.length) return;
      const dt = e.dataTransfer;
      dt.effectAllowed = 'move';
      dt.setData(MIME, JSON.stringify(items));
      dt.setData('text/plain', items.map((r) => refName(ixRef.current, r)).join('\n'));
      if (items.length > 1) {
        // a chip "3 devices" under the pointer instead of the one row the drag started on
        const chip = document.createElement('div');
        chip.textContent = describeItems(t, items);
        chip.dir = document.documentElement.dir || 'ltr';
        chip.style.cssText =
          'position:fixed;top:-100px;left:-100px;padding:6px 12px;border-radius:999px;' +
          'font:600 13px system-ui,sans-serif;background:var(--accent);color:var(--on-accent);' +
          'white-space:nowrap';
        document.body.appendChild(chip);
        dt.setDragImage(chip, 12, 14);
        setTimeout(() => chip.remove(), 0);
      }
      setDrag({ refs: items, over: null, ok: false });
    },
    [canMove, t, setDrag],
  );
  const endDrag = useCallback(() => setDrag(null), [setDrag]);
  const dragging = useCallback(() => dragRef.current !== null, []);

  const dragOver = useCallback(
    (key: string, target: number | null): DropCheck => {
      const d = dragRef.current;
      if (!d) return 'empty';
      const check = dropCheck(ixRef.current, d.refs, target);
      const ok = check === 'ok';
      if (d.over !== key || d.ok !== ok) setDrag({ ...d, over: key, ok });
      return check;
    },
    [setDrag],
  );
  const dragLeave = useCallback(
    (key: string) => {
      const d = dragRef.current;
      if (d && d.over === key) setDrag({ ...d, over: null, ok: false });
    },
    [setDrag],
  );
  const drop = useCallback(
    (target: number | null) => {
      const d = dragRef.current;
      setDrag(null);
      if (!d || dropCheck(ixRef.current, d.refs, target) !== 'ok') return;
      setStep({ kind: 'confirm', refs: d.refs, target });
    },
    [setDrag],
  );

  const openPicker = useCallback(
    (refs: MoveRef[]) => {
      const items = normalizeMove(ixRef.current, refs);
      if (canMove && items.length) setStep({ kind: 'pick', refs: items });
    },
    [canMove],
  );
  const setRevealer = useCallback((fn: ((groupIds: number[]) => void) | null) => {
    revealer.current = fn;
  }, []);

  // [ops] the move is one tree.move operation (all or nothing, no ceiling); the dialog shows its
  // progress and "Continue in background"; the old onSuccess runs when it finishes
  const moveTarget = useRef<number | null>(null);
  const move = useOperationDialog(step?.kind === 'confirm', (op) => {
    void qc.invalidateQueries({ queryKey: qk.tree });
    void qc.invalidateQueries({ queryKey: qk.dashboard });
    void qc.invalidateQueries({ queryKey: ['devices'] });
    void qc.invalidateQueries({ queryKey: ['device'] });
    void qc.invalidateQueries({ queryKey: ['groups'] });
    void qc.invalidateQueries({ queryKey: ['group'] });
    void qc.invalidateQueries({ queryKey: ['overview-map'] });
    if (op.state === 'succeeded') {
      if (moveTarget.current !== null) revealer.current?.([moveTarget.current]);
      setSel(new Set());
    }
    moveWarnings(op); // the same notice as a direct move (nothing when it carries none)
  });

  const value = useMemo<TreeMoveApi>(
    () => ({
      canMove,
      selection,
      anchor,
      setSelection,
      clearSelection,
      drag,
      dragging,
      beginDrag,
      endDrag,
      dragOver,
      dragLeave,
      drop,
      openPicker,
      setRevealer,
    }),
    [
      canMove,
      selection,
      anchor,
      setSelection,
      clearSelection,
      drag,
      dragging,
      beginDrag,
      endDrag,
      dragOver,
      dragLeave,
      drop,
      openPicker,
      setRevealer,
    ],
  );

  const close = () => setStep(null);

  return (
    <Ctx.Provider value={value}>
      {children}
      {step?.kind === 'pick' && groups && (
        <MovePicker
          groups={groups}
          ix={ix}
          refs={step.refs}
          onClose={close}
          onPick={(target) => setStep({ kind: 'confirm', refs: step.refs, target })}
        />
      )}
      {step?.kind === 'confirm' && (
        <MoveConfirm
          ix={ix}
          refs={step.refs}
          target={step.target}
          busy={move.pending}
          error={move.error ? moveError(t, move.error, ix) : null}
          onClose={close}
          onConfirm={() => {
            moveTarget.current = step.target;
            move.run(
              'tree.move',
              moveBody(ixRef.current, step.refs, step.target) as unknown as Record<string, unknown>,
            );
          }}
          progress={
            move.op && (
              <DialogProgress
                dialog={move}
                onClose={close}
                resultText={() =>
                  t('treeMove.done', { target: targetName(t, ixRef.current, step.target) })
                }
              />
            )
          }
        />
      )}
    </Ctx.Provider>
  );
}

const MAX_LISTED = 8;

function MoveConfirm({
  ix,
  refs,
  target,
  busy,
  error,
  onClose,
  onConfirm,
  progress,
}: {
  ix: MoveIndex;
  refs: MoveRef[];
  target: number | null;
  busy: boolean;
  error: string | null;
  onClose: () => void;
  onConfirm: () => void;
  /** [ops] the started move's progress: replaces the confirmation */
  progress?: ReactNode;
}) {
  const { t } = useTranslation();
  const items = normalizeMove(ix, refs);
  const listed = items.slice(0, MAX_LISTED);
  // the server says what changes (it knows the inheritance rules); nothing moves until confirmed
  const body = moveBody(ix, refs, target);
  const preview = useQuery({
    queryKey: ['treeMovePreview', body],
    queryFn: () => endpoints.treeMovePreview(body),
    retry: false,
    staleTime: 0,
    gcTime: 0,
    // [ops] once the move started the preview is not asked again (the tree changes under it)
    enabled: !progress,
  });
  const shownError = error ?? (preview.error ? moveError(t, preview.error, ix) : null);
  return (
    <Modal
      open
      testId="move-confirm"
      title={t('treeMove.confirmTitle', {
        what: describeItems(t, items),
        target: targetName(t, ix, target),
      })}
      onClose={onClose}
      footer={
        progress ? (
          <DialogProgressFooter onClose={onClose} />
        ) : (
          <>
            <Button onClick={onClose}>{t('common.cancel')}</Button>
            <Button
              variant="primary"
              busy={busy}
              disabled={!preview.data}
              onClick={onConfirm}
              data-testid="move-confirm-ok"
            >
              {t('treeMove.move')}
            </Button>
          </>
        )
      }
    >
      {progress ?? (
        <>
          <ul className="m-0 grid list-none gap-1 p-0 text-sm" data-testid="move-confirm-items">
            {listed.map((r) => (
              <li key={refKey(r)} className="flex min-w-0 items-center gap-2">
                {r.kind === 'group' ? (
                  <FolderIcon size={14} className="shrink-0 text-ink-subtle" />
                ) : (
                  <ServerIcon size={14} className="shrink-0 text-ink-subtle" />
                )}
                <bdi className="min-w-0 truncate font-medium">{refName(ix, r)}</bdi>
              </li>
            ))}
            {items.length > listed.length && (
              <li className="text-ink-muted">
                {t('treeMove.andMore', { count: items.length - listed.length })}
              </li>
            )}
          </ul>
          <p className="m-0 mt-3 text-[13.5px] text-ink-muted" data-testid="move-confirm-hint">
            {t('treeMove.inheritHint')}
          </p>
          {preview.isLoading && (
            <p className="m-0 mt-3 flex items-center gap-2 text-[13.5px] text-ink-muted">
              <Spinner className="h-3.5 w-3.5" /> {t('treeMove.checking')}
            </p>
          )}
          {preview.data && <MoveEffects effects={preview.data.effects} />}
          {shownError && (
            <div
              role="alert"
              className="mt-3 rounded-lg bg-status-down-soft px-4 py-3 text-[14.5px] text-ink"
            >
              {shownError}
            </div>
          )}
        </>
      )}
    </Modal>
  );
}

const MAX_NAMES = 5;

/** Device names, the first few inline and the rest behind "and N more". */
function DeviceNames({ devices }: { devices: TreeMoveEffect['devices'] }) {
  const { t } = useTranslation();
  const first = devices.slice(0, MAX_NAMES);
  const rest = devices.slice(MAX_NAMES);
  const names = (list: TreeMoveEffect['devices']) =>
    list.map((d, i) => (
      <span key={d.id}>
        {i > 0 && ', '}
        <bdi className="font-medium">{d.name}</bdi>
      </span>
    ));
  return (
    <div className="mt-1 text-[13px]" data-testid="move-effect-devices">
      {names(first)}
      {rest.length > 0 && (
        <details className="mt-1">
          <summary className="cursor-pointer text-ink-muted">
            {t('treeMove.andMore', { count: rest.length })}
          </summary>
          {names(rest)}
        </details>
      )}
    </div>
  );
}

function sideLabel(t: TFunction, setting: TreeMoveEffect['setting'], s: TreeMoveSide): string {
  if (setting === 'dependency')
    return s.device_name
      ? t('treeMove.effect.dependsOn', { name: s.device_name })
      : t('treeMove.effect.noneValue');
  // [profiles] the deciding node's profile, when it decides by a profile
  if (s.source === 'group')
    return s.profile_name
      ? t('treeMove.effect.groupProfile', { name: s.group_name ?? '', profile: s.profile_name })
      : t('treeMove.effect.group', { name: s.group_name ?? '' });
  if (s.source === 'default') return t('treeMove.effect.snmpDefault');
  if (s.source === 'device')
    return s.profile_name
      ? t('treeMove.effect.ownProfile', { profile: s.profile_name })
      : t('treeMove.effect.own');
  return t('treeMove.effect.noneValue');
}

/** [tree-move] What the move changes (server preview): SNMP as a warning, SSH and dependency. */
function MoveEffects({ effects }: { effects: TreeMoveEffect[] }) {
  const { t } = useTranslation();
  if (!effects.length)
    return (
      <p className="m-0 mt-3 text-[13.5px] text-ink-muted" data-testid="move-effects-none">
        {t('treeMove.effect.none')}
      </p>
    );
  return (
    <div className="mt-3 grid gap-2" data-testid="move-effects">
      {effects.map((e, i) => {
        const what = t('treeMove.devices', { count: e.devices.length });
        const vars = {
          what,
          from: sideLabel(t, e.setting, e.before),
          to: sideLabel(t, e.setting, e.after),
        };
        const sensors = e.devices.reduce((n, d) => n + (d.snmp_sensors ?? 0), 0);
        const snmp = e.setting === 'snmp';
        return (
          <div
            key={i}
            role={snmp ? 'alert' : undefined}
            data-testid={`move-effect-${e.setting}`}
            className={cx(
              'rounded-lg px-4 py-3 text-[13.5px] text-ink',
              snmp ? 'bg-status-warning-soft' : 'bg-chip',
            )}
          >
            <div className="flex gap-2">
              {snmp && <AlertIcon size={15} className="mt-0.5 shrink-0 text-status-warning" />}
              <span>
                {snmp && e.before.source === 'group' && e.after.source === 'default'
                  ? t('treeMove.effect.snmpLose', { what, group: e.before.group_name ?? '' })
                  : t(`treeMove.effect.${e.setting}`, vars)}
                {snmp && sensors > 0 && (
                  <> {t('treeMove.effect.snmpSensors', { count: sensors })}</>
                )}
              </span>
            </div>
            <DeviceNames devices={e.devices} />
          </div>
        );
      })}
    </div>
  );
}

function MovePicker({
  groups,
  ix,
  refs,
  onClose,
  onPick,
}: {
  groups: TreeGroup[];
  ix: MoveIndex;
  refs: MoveRef[];
  onClose: () => void;
  onPick: (target: number | null) => void;
}) {
  const { t } = useTranslation();
  const [q, setQ] = useState('');
  const [picked, setPicked] = useState<number | null | undefined>(undefined);
  const options = useMemo(() => pickerOptions(groups, ix, refs, q), [groups, ix, refs, q]);
  const valid = picked !== undefined && options.some((o) => o.id === picked && o.check === 'ok');
  const note = (c: DropCheck) =>
    c === 'same'
      ? t('treeMove.note.same')
      : c === 'self' || c === 'cycle'
        ? t('treeMove.note.inside')
        : '';
  return (
    <Modal
      open
      testId="move-picker"
      title={t('treeMove.pickTitle', { what: describeItems(t, refs) })}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant="primary"
            disabled={!valid}
            onClick={() => valid && onPick(picked ?? null)}
            data-testid="move-picker-next"
          >
            {t('treeMove.next')}
          </Button>
        </>
      }
    >
      <Input
        value={q}
        onChange={(e) => setQ(e.target.value)}
        placeholder={t('treeMove.findGroup')}
        aria-label={t('treeMove.findGroup')}
        className="mb-3 h-9 text-sm"
      />
      <div
        role="radiogroup"
        aria-label={t('treeMove.targetGroup')}
        className="grid max-h-[50vh] gap-0.5 overflow-y-auto"
        data-testid="move-picker-list"
      >
        {!options.length && <p className="m-0 p-2 text-sm text-ink-muted">{t('tree.noMatch')}</p>}
        {options.map((o) => {
          const ok = o.check === 'ok';
          const label = o.id === null ? t('treeMove.topLevel') : o.name;
          return (
            <label
              key={o.id ?? 'root'}
              data-testid="move-picker-option"
              data-disabled={!ok || undefined}
              className={cx(
                'flex min-h-[36px] items-center gap-2.5 rounded-[10px] pe-2 text-sm',
                ok ? 'cursor-pointer hover:bg-surface-hover' : 'cursor-not-allowed text-ink-subtle',
                picked === o.id && ok && 'bg-nav-active font-semibold',
              )}
              style={{ paddingInlineStart: `${o.depth * 16 + 8}px` }}
            >
              <input
                type="radio"
                className={cx(RADIO, 'disabled:cursor-not-allowed disabled:opacity-40')}
                name="move-target"
                aria-label={label}
                checked={picked === o.id}
                disabled={!ok}
                onChange={() => setPicked(o.id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && ok) {
                    e.preventDefault();
                    onPick(o.id);
                  }
                }}
              />
              <FolderIcon size={14} className="shrink-0 text-ink-subtle" />
              <bdi className="min-w-0 flex-1 truncate">{label}</bdi>
              {!ok && note(o.check) && (
                <span className="shrink-0 text-xs text-ink-subtle">{note(o.check)}</span>
              )}
            </label>
          );
        })}
      </div>
    </Modal>
  );
}
