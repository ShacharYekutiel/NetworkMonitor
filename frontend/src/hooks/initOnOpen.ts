import { useEffect, useRef } from 'react';

/**
 * Fills a form once per open: `init` runs (with the props of the current render) when `open`
 * turns true and when the form is opened for another entity (`key`, e.g. the node's id). A new
 * object for the same entity while the form is open (a WebSocket cache patch, a refetch after an
 * invalidation) does not run it again, so the user's unsaved edits are never replaced by
 * background data.
 */
export function useInitOnOpen(open: boolean, key: string | number | null, init: () => void) {
  const initRef = useRef(init);
  initRef.current = init;
  useEffect(() => {
    if (open) initRef.current();
  }, [open, key]);
}
