// A menu that floats over the page (portal into <body>, `position: fixed`) next to the field that opened
// it. Cards are `overflow: hidden` (wide tables scroll inside them), so a menu that is an absolute child of a
// card is cut off at the card's edge and hidden behind what follows it (owner test round, release-infra
// f4763057: the VM list's "Host" filter). A fixed menu in <body> is never clipped by an ancestor.
import { useLayoutEffect, useRef, useState, type CSSProperties, type RefObject } from 'react';

/** Distance kept from the viewport edges, px. */
export const FLOAT_EDGE = 8;
/** Gap between the field and its menu, px. */
export const FLOAT_GAP = 4;

type Rect = { top: number; bottom: number; left: number; right: number; width: number };

/**
 * Where a menu goes for an anchor `a` (viewport coordinates): as wide as the anchor (at least `minWidth`,
 * never wider than the viewport less the edges), aligned to the anchor's inline-start edge (its right edge in
 * RTL) and shifted to stay on screen; below the anchor, or above it when the menu does not fit below and
 * there is more room above. `maxHeight` caps the menu to the room on that side (the menu scrolls inside).
 */
export function placeFloating(
  a: Rect,
  menu: { height: number },
  view: { width: number; height: number },
  opts: { rtl: boolean; maxHeight: number; minWidth?: number },
): { top: number; left: number; width: number; maxHeight: number; placement: 'below' | 'above' } {
  const width = Math.min(Math.max(a.width, opts.minWidth ?? 0), view.width - 2 * FLOAT_EDGE);
  const want = opts.rtl ? a.right - width : a.left;
  const left = Math.max(FLOAT_EDGE, Math.min(want, view.width - width - FLOAT_EDGE));
  const below = view.height - a.bottom - FLOAT_GAP - FLOAT_EDGE;
  const above = a.top - FLOAT_GAP - FLOAT_EDGE;
  const h = Math.min(menu.height, opts.maxHeight);
  const up = h > below && above > below;
  const maxHeight = Math.max(0, Math.min(opts.maxHeight, up ? above : below));
  const shown = Math.min(h, maxHeight);
  return {
    top: up ? a.top - FLOAT_GAP - shown : a.bottom + FLOAT_GAP,
    left,
    width,
    maxHeight,
    placement: up ? 'above' : 'below',
  };
}

/**
 * Fixed-position style for the open menu `menu` of `anchor`; follows scrolling (any scroll container) and
 * resizing. `onAway` runs when the anchor has left the viewport (scrolled out of sight), to close the menu.
 * The style is `visibility: hidden` until measured, so the menu never flashes at a wrong place.
 */
export function useFloatingPlacement(
  open: boolean,
  anchor: RefObject<HTMLElement | null>,
  menu: RefObject<HTMLElement | null>,
  opts: { maxHeight: number; minWidth?: number; onAway?: () => void },
): CSSProperties {
  const [pos, setPos] = useState<ReturnType<typeof placeFloating> | null>(null);
  const { maxHeight, minWidth } = opts;
  const away = useRef(opts.onAway);
  away.current = opts.onAway;
  useLayoutEffect(() => {
    if (!open) {
      setPos(null);
      return;
    }
    const place = () => {
      const a = anchor.current;
      if (!a) return;
      const r = a.getBoundingClientRect();
      const vw = document.documentElement.clientWidth || window.innerWidth;
      const vh = document.documentElement.clientHeight || window.innerHeight;
      if (away.current && (r.bottom < 0 || r.top > vh)) {
        away.current();
        return;
      }
      const rtl = getComputedStyle(a).direction === 'rtl';
      const height = menu.current?.scrollHeight ?? 0;
      setPos(placeFloating(r, { height }, { width: vw, height: vh }, { rtl, maxHeight, minWidth }));
    };
    place();
    // the menu's own content changes height (options arrive): place it again
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(place) : null;
    if (menu.current) ro?.observe(menu.current);
    if (anchor.current) ro?.observe(anchor.current);
    const onScroll = (e: Event) => {
      // scrolling inside the menu itself does not move it
      if (menu.current && e.target instanceof Node && menu.current.contains(e.target)) return;
      place();
    };
    window.addEventListener('resize', place);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      ro?.disconnect();
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open, anchor, menu, maxHeight, minWidth]);
  if (!pos) return { position: 'fixed', top: 0, left: 0, visibility: 'hidden' };
  return {
    position: 'fixed',
    top: pos.top,
    left: pos.left,
    width: pos.width,
    maxHeight: pos.maxHeight,
  };
}
