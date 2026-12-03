// [infra-S1] Windowed rows (architecture § IT.6.10): a list of fixed-height rows inside its own
// scroll container renders only the rows in view plus an overscan, with spacers for the rest. Our
// own code, no package (infra-team.md "No new npm package").
import { useCallback, useLayoutEffect, useRef, useState } from 'react';

export type RowWindow = {
  /** first rendered row (inclusive) */
  start: number;
  /** last rendered row (exclusive) */
  end: number;
  /** height of the spacer before the first rendered row */
  padStart: number;
  /** height of the spacer after the last rendered row */
  padEnd: number;
};

/** Height assumed while the container has not been measured (jsdom, first render). */
export const FALLBACK_VIEWPORT = 600;

/** The rows to render for a scroll position (pure; unit-tested). */
export function windowRange(
  scrollTop: number,
  viewport: number,
  rowHeight: number,
  count: number,
  overscan: number,
): RowWindow {
  if (count <= 0 || rowHeight <= 0) return { start: 0, end: 0, padStart: 0, padEnd: 0 };
  const view = viewport > 0 ? viewport : FALLBACK_VIEWPORT;
  const top = Math.max(0, Math.min(scrollTop, count * rowHeight));
  const first = Math.floor(top / rowHeight);
  const visible = Math.ceil(view / rowHeight) + 1;
  const start = Math.max(0, first - overscan);
  const end = Math.min(count, first + visible + overscan);
  return { start, end, padStart: start * rowHeight, padEnd: (count - end) * rowHeight };
}

/**
 * Attach `ref` to the scroll container (fixed height, `overflow: auto`); `offset` is the height of
 * anything inside the container above the first row (a sticky table header), so the window starts
 * at the right row.
 */
export function useWindowedRows<T extends HTMLElement>({
  count,
  rowHeight,
  overscan = 8,
  offset = 0,
}: {
  count: number;
  rowHeight: number;
  overscan?: number;
  offset?: number;
}) {
  const ref = useRef<T>(null);
  const [pos, setPos] = useState({ top: 0, height: 0 });
  const frame = useRef<number | null>(null);

  const measure = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const next = { top: el.scrollTop, height: el.clientHeight };
    setPos((p) => (p.top === next.top && p.height === next.height ? p : next));
  }, []);

  const onScroll = useCallback(() => {
    if (frame.current !== null) return;
    const raf =
      typeof requestAnimationFrame === 'function'
        ? requestAnimationFrame
        : (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0) as unknown as number;
    frame.current = raf(() => {
      frame.current = null;
      measure();
    });
  }, [measure]);

  useLayoutEffect(() => {
    measure();
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => measure());
    ro.observe(el);
    return () => ro.disconnect();
  }, [measure]);

  /** Back to the first row (a new filter or sort). */
  const scrollToTop = useCallback(() => {
    const el = ref.current;
    if (el) el.scrollTop = 0;
    setPos((p) => (p.top === 0 ? p : { ...p, top: 0 }));
  }, []);

  const win = windowRange(
    Math.max(0, pos.top - offset),
    Math.max(0, pos.height - offset),
    rowHeight,
    count,
    overscan,
  );
  return { ref, onScroll, scrollToTop, ...win };
}
