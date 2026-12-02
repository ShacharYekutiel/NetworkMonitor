// [dash-D1] Pointer dragging of the dashboard grid (architecture § IT.2.6), desktop and phone,
// mouse, pen and touch alike: `pointerdown` on a handle → pointer capture; `pointermove` → the
// ghost follows the pointer and the layout preview is computed from the layout at pick-up (never
// cumulative, so a cancelled drag leaves no trace); `pointerup` → drop; `pointercancel` / Escape
// → restore. Auto-scroll near the viewport's top / bottom edge. Handles carry
// `touch-action: none`; nothing else does, so a touch screen scrolls everywhere else.
import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import type { DashWidget } from '../api/dashboards';
import {
  cellFromPoint,
  colWidth,
  mobileOrder,
  moveInOrder,
  moveTo,
  resizeTo,
  spanFromPx,
  GAP_PX,
  MAX_H,
  ROW_PX,
  type Dir,
} from '../lib/dashGrid';
import type { Draft, EditorAction } from '../pages/dash/editorState';

export type Ghost = { id: string; left: number; top: number; width: number; height: number };

type Session = {
  id: string;
  kind: 'move' | 'resize';
  origin: Draft;
  el: HTMLElement;
  pointerId: number;
  /** pointer offset inside the widget at pick-up (px, physical) */
  dx: number;
  dy: number;
  /** pointer offset from the widget's logical start edge (px) */
  dStart: number;
  width: number;
  height: number;
  /** phone: widget tops / bottoms at pick-up in document coordinates (origin order) */
  slots: { id: string; top: number; bottom: number }[];
  topDoc: number;
  lastKey: string;
  x: number;
  y: number;
  raf: number;
};

/** Auto-scroll step (px per frame) for a pointer `y` px from the top of a `h` px viewport. */
export function autoScrollStep(y: number, h: number, edge = 48, max = 18): number {
  if (y < edge) return -Math.ceil(((edge - Math.max(0, y)) / edge) * max);
  if (y > h - edge) return Math.ceil(((Math.min(h, y) - (h - edge)) / edge) * max);
  return 0;
}

export function useGridDrag({
  gridRef,
  dir,
  phone,
  getDraft,
  dispatch,
  onDone,
}: {
  gridRef: RefObject<HTMLElement | null>;
  dir: Dir;
  phone: boolean;
  /** the draft at this moment (read at pick-up) */
  getDraft: () => Draft;
  dispatch: (a: EditorAction) => void;
  /** after a drop / cancel (announcements, focus) */
  onDone?: (id: string, how: 'drop' | 'cancel') => void;
}) {
  const s = useRef<Session | null>(null);
  const [ghost, setGhost] = useState<Ghost | null>(null);

  const preview = useCallback(() => {
    const ss = s.current;
    const grid = gridRef.current;
    if (!ss || !grid) return;
    const def = ss.origin.definition;
    if (phone) {
      if (ss.kind === 'move') {
        const yDoc = ss.y + window.scrollY;
        const others = ss.slots.filter((x) => x.id !== ss.id);
        const index = others.filter((x) => (x.top + x.bottom) / 2 < yDoc).length;
        const order = moveInOrder(mobileOrder(def), ss.id, index);
        const key = `o${index}`;
        if (key !== ss.lastKey) {
          ss.lastKey = key;
          dispatch({ type: 'mobile', mobile: { ...def.mobile, order } });
        }
      } else {
        const h = Math.min(
          MAX_H,
          Math.max(1, spanFromPx(ss.y + window.scrollY - ss.topDoc, 'y', 0)),
        );
        const key = `h${h}`;
        if (key !== ss.lastKey) {
          ss.lastKey = key;
          dispatch({
            type: 'mobile',
            mobile: { ...def.mobile, heights: { ...def.mobile.heights, [ss.id]: h } },
          });
        }
      }
    } else {
      const r = grid.getBoundingClientRect();
      const rect = { left: r.left, top: r.top, width: r.width };
      const half = colWidth(r.width) / 2;
      const cur = def.widgets.find((w) => w.id === ss.id)!;
      let next: DashWidget[];
      let key: string;
      if (ss.kind === 'move') {
        const startEdge = dir === 'rtl' ? ss.x + ss.dStart : ss.x - ss.dStart;
        const cell = cellFromPoint(
          rect,
          { x: startEdge + (dir === 'rtl' ? -half : half), y: ss.y - ss.dy + ROW_PX / 2 },
          dir,
        );
        key = `m${cell.x},${cell.y}`;
        next = moveTo(def.widgets, ss.id, cell.x, cell.y);
      } else {
        const stride = colWidth(r.width) + GAP_PX;
        const startPx = dir === 'rtl' ? r.right - cur.x * stride : r.left + cur.x * stride;
        const across = dir === 'rtl' ? startPx - ss.x : ss.x - startPx;
        const w = spanFromPx(across, 'x', r.width);
        const h = spanFromPx(ss.y - (r.top + cur.y * (ROW_PX + GAP_PX)), 'y', r.width);
        key = `r${w},${h}`;
        next = resizeTo(def.widgets, ss.id, w, h);
      }
      if (key !== ss.lastKey) {
        ss.lastKey = key;
        dispatch({ type: 'layout', widgets: next });
      }
    }
    if (ss.kind === 'move')
      setGhost({
        id: ss.id,
        left: ss.x - ss.dx,
        top: ss.y - ss.dy,
        width: ss.width,
        height: ss.height,
      });
  }, [gridRef, dir, phone, dispatch]);

  const end = useCallback(
    (how: 'drop' | 'cancel') => {
      const ss = s.current;
      if (!ss) return;
      s.current = null;
      cancelAnimationFrame(ss.raf);
      try {
        ss.el.releasePointerCapture?.(ss.pointerId);
      } catch {
        /* already released */
      }
      setGhost(null);
      dispatch({ type: how === 'drop' ? 'drop' : 'cancel' });
      onDone?.(ss.id, how);
    },
    [dispatch, onDone],
  );

  // listeners live on the document while a drag is active (pointer capture routes the events to
  // the handle, and they bubble up)
  useEffect(() => {
    const move = (e: PointerEvent) => {
      const ss = s.current;
      if (!ss || e.pointerId !== ss.pointerId) return;
      e.preventDefault();
      ss.x = e.clientX;
      ss.y = e.clientY;
      preview();
    };
    const up = (e: PointerEvent) => {
      if (s.current && e.pointerId === s.current.pointerId) end('drop');
    };
    const cancel = (e: PointerEvent) => {
      if (s.current && e.pointerId === s.current.pointerId) end('cancel');
    };
    const key = (e: KeyboardEvent) => {
      if (s.current && e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        end('cancel');
      }
    };
    document.addEventListener('pointermove', move, { passive: false });
    document.addEventListener('pointerup', up);
    document.addEventListener('pointercancel', cancel);
    document.addEventListener('keydown', key, true);
    return () => {
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerup', up);
      document.removeEventListener('pointercancel', cancel);
      document.removeEventListener('keydown', key, true);
    };
  }, [preview, end]);

  // a drag never outlives the editor
  useEffect(() => () => void (s.current && cancelAnimationFrame(s.current.raf)), []);

  const scrollLoop = useCallback(() => {
    const ss = s.current;
    if (!ss) return;
    const step = autoScrollStep(ss.y, window.innerHeight);
    if (step) {
      window.scrollBy(0, step);
      preview();
    }
    ss.raf = requestAnimationFrame(scrollLoop);
  }, [preview]);

  /** `pointerdown` of a move or resize handle. */
  const start = useCallback(
    (e: React.PointerEvent<HTMLElement>, id: string, kind: 'move' | 'resize') => {
      if (s.current) return;
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      const grid = gridRef.current;
      const cell = grid?.querySelector<HTMLElement>(`[data-cell="${id}"]`);
      if (!grid || !cell) return;
      e.preventDefault();
      const el = e.currentTarget;
      try {
        el.setPointerCapture?.(e.pointerId);
      } catch {
        /* synthetic events have no active pointer */
      }
      const r = cell.getBoundingClientRect();
      const origin = getDraft();
      const slots = phone
        ? mobileOrder(origin.definition).map((wid) => {
            const c = grid.querySelector<HTMLElement>(`[data-cell="${wid}"]`);
            const rr = c?.getBoundingClientRect();
            return {
              id: wid,
              top: (rr?.top ?? 0) + window.scrollY,
              bottom: (rr?.bottom ?? 0) + window.scrollY,
            };
          })
        : [];
      dispatch({ type: 'grab', id, kind, via: 'pointer' });
      s.current = {
        id,
        kind,
        origin,
        el,
        pointerId: e.pointerId,
        dx: e.clientX - r.left,
        dy: e.clientY - r.top,
        dStart: dir === 'rtl' ? r.right - e.clientX : e.clientX - r.left,
        width: r.width,
        height: r.height,
        slots,
        topDoc: r.top + window.scrollY,
        lastKey: '',
        x: e.clientX,
        y: e.clientY,
        raf: 0,
      };
      s.current.raf = requestAnimationFrame(scrollLoop);
      if (kind === 'move')
        setGhost({ id, left: r.left, top: r.top, width: r.width, height: r.height });
    },
    [gridRef, getDraft, dispatch, dir, phone, scrollLoop],
  );

  return { start, ghost, active: () => s.current?.id ?? null };
}
