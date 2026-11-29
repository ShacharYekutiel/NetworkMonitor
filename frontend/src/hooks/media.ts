import { useEffect, useState } from 'react';

/**
 * [1.7.0] The layout's tablet breakpoint (docs/design-system/IMPLEMENTATION.md: below 1024px the
 * side menu is a drawer). A pinned menu docks only from this width on.
 */
export const DOCK_MIN_WIDTH = 1024;

/** True while the viewport is at least `minPx` wide (true where matchMedia is unavailable). */
export function useMinWidth(minPx: number): boolean {
  const q = `(min-width: ${minPx}px)`;
  const [wide, setWide] = useState(() =>
    typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(q).matches : true,
  );
  useEffect(() => {
    if (!window.matchMedia) return;
    const m = window.matchMedia(q);
    setWide(m.matches);
    const h = () => setWide(m.matches);
    m.addEventListener?.('change', h);
    return () => m.removeEventListener?.('change', h);
  }, [q]);
  return wide;
}
