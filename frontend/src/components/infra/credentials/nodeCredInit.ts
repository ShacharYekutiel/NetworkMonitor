import { useState } from 'react';
import type { NodeCredentialState } from '../../../api/infra';
import { useInitOnOpen } from '../../../hooks/initOnOpen';

/**
 * Once-per-open initialisation of one node-credential section of the group / device form, whose
 * stored state comes from the `node-credentials` query (which may still be loading when the form
 * opens).
 *
 * Design: `useInitOnOpen` keyed on the node id plus "has the query's data arrived for this open"
 * (`loaded`). So `init` runs
 *  - when the form opens (with the cached state if there is one, else with no state: the section
 *    shows "Loading" meanwhile),
 *  - once more when the data first arrives during this open (the key goes from `<id>:loading` to
 *    `<id>:loaded`),
 *  - and never again while the form stays open: a refetch (another admin's save invalidates the
 *    query, a window-focus refetch) changes `state` but not the key, so the user's unsaved choice and
 *    typed values stay. A new node (no id) has nothing to load and is `loaded` from the start.
 * `loaded` only goes back to false if the query's cache entry were removed (nothing does that for
 * `nodeCreds`); the form would then re-fill when the data comes back, like a fresh open.
 *
 * `base` is the stored state as the form was filled from it. The "only what changed" logic (mode /
 * profile / saved manual data, the existing secrets the manual fields merge over) compares against
 * it, never against the live state, so a value someone else changed meanwhile is not sent back.
 * `reset(s)` re-fills the section from `s` explicitly: after the user's own copy-from-profile or a
 * successful save of this section the stored state is the user's, and the form follows it.
 */
export function useNodeCredInit(
  open: boolean,
  nodeId: number | null,
  state: NodeCredentialState | undefined,
  loaded: boolean,
  init: (s: NodeCredentialState | undefined) => void,
): { base: NodeCredentialState | undefined; reset: (s: NodeCredentialState | undefined) => void } {
  const [base, setBase] = useState<NodeCredentialState | undefined>(state);
  const reset = (s: NodeCredentialState | undefined) => {
    setBase(s);
    init(s);
  };
  useInitOnOpen(open, `${nodeId ?? 'new'}:${loaded ? 'loaded' : 'loading'}`, () => reset(state));
  return { base, reset };
}
