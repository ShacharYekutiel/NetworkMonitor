// [dash-D1] Keyboard editing of the dashboard grid (architecture § IT.2.6): on the drag handle,
// Space / Enter picks up (aria-pressed) and drops, arrows move one cell (Left / Right are screen
// directions), Shift + arrows resize, Escape cancels; on a phone Up / Down move in the order and
// Shift + Up / Down change the height. Every step is announced.
import { useCallback } from 'react';
import { ARROWS, keyStep, mobileKeyStep, type ArrowKey, type Dir } from '../lib/dashGrid';
import type { EditorAction, EditorState } from '../pages/dash/editorState';

export type KeyAnnounce = (id: string, what: 'grabbed' | 'moved' | 'dropped' | 'cancelled') => void;

/** The editor action of one key on widget `id`'s handle (null = the key is not ours). Pure. */
export function keyAction(
  s: EditorState,
  id: string,
  key: string,
  shift: boolean,
  dir: Dir,
  phone: boolean,
): { action: EditorAction; what: 'grabbed' | 'moved' | 'dropped' | 'cancelled' } | null {
  const grabbed = s.grab?.id === id && s.grab.via === 'keyboard';
  if (!grabbed) {
    if ((key === ' ' || key === 'Enter') && s.mode === 'editing')
      return { action: { type: 'grab', id, kind: 'move', via: 'keyboard' }, what: 'grabbed' };
    return null;
  }
  if (key === ' ' || key === 'Enter') return { action: { type: 'drop' }, what: 'dropped' };
  if (key === 'Escape') return { action: { type: 'cancel' }, what: 'cancelled' };
  if (!(ARROWS as readonly string[]).includes(key)) return null;
  const def = s.draft.definition;
  if (phone) {
    if (key !== 'ArrowUp' && key !== 'ArrowDown')
      return { action: { type: 'mobile', mobile: def.mobile }, what: 'moved' };
    return {
      action: { type: 'mobile', mobile: mobileKeyStep(def, id, key, shift) },
      what: 'moved',
    };
  }
  return {
    action: { type: 'layout', widgets: [...keyStep(def.widgets, id, key as ArrowKey, shift, dir)] },
    what: 'moved',
  };
}

export function useGridKeyboard({
  state,
  dispatch,
  dir,
  phone,
  announce,
}: {
  state: EditorState;
  dispatch: (a: EditorAction) => void;
  dir: Dir;
  phone: boolean;
  announce: KeyAnnounce;
}) {
  return useCallback(
    (e: React.KeyboardEvent, id: string) => {
      const r = keyAction(state, id, e.key, e.shiftKey, dir, phone);
      if (!r) return;
      e.preventDefault();
      e.stopPropagation();
      dispatch(r.action);
      announce(id, r.what);
    },
    [state, dispatch, dir, phone, announce],
  );
}
