// [infra-F0] IT-X19: the group / device form saves the node (`POST` / `PATCH`) and then the
// `http_api` node credential (`PUT`), two requests (api.md "Node credentials saved after the node").
// When the node saved and the credential did not, the form keeps the saved node: a second Save
// re-sends only what failed (the `PUT`, plus a `PATCH` of the node when the user changed its
// fields since), never a second `POST`, and the message says that the node itself was saved.
// [infra-S7] NL-V 5: a node PATCH (group / device move through the form) shows its move warnings.
import { useEffect, useRef } from 'react';
import type { TFunction } from 'i18next';
import { errorMessage, type ErrorContext } from '../../../lib/errors';
import type { InfraT } from '../../../i18n/infra';
import { isApiError } from '../../../api/client';
import { useMoveWarnings } from '../../../hooks/moveWarnings';

/** The node saved, its `http_api` credential did not; `credsError` is the credential request's error. */
export class NodeSavedCredsError<N> extends Error {
  readonly node: N;
  readonly credsError: unknown;
  constructor(node: N, credsError: unknown) {
    super('node saved, credentials not saved');
    this.name = 'NodeSavedCredsError';
    this.node = node;
    this.credsError = credsError;
  }
}

export function isNodeSavedCredsError(e: unknown): e is NodeSavedCredsError<unknown> {
  return e instanceof NodeSavedCredsError;
}

/** "The device was saved. Its infrastructure credentials … were not saved: <reason>" (group variant). */
export function nodeSaveErrorText(
  t: TFunction,
  ti: InfraT,
  e: unknown,
  what: 'device' | 'group',
  ctx?: ErrorContext,
): string {
  if (isNodeSavedCredsError(e))
    return ti(`f0.cred.nodeSavedCredsFailed.${what}`, {
      // [infra-S5] NTLM refused by the protection: said in the viewer's language (the section links it)
      reason:
        isApiError(e.credsError) && e.credsError.code === 'ntlm_disabled'
          ? ti('s5.ntlmOff')
          : errorMessage(t, e.credsError, ctx),
    });
  return errorMessage(t, e, ctx);
}

type Done<N> = { node: N; body: string };

/**
 * `save(body)` for the form's mutation. `existing` is the node the form edits (undefined for a new
 * one); `update` receives the body through `forUpdate` when a node created by this dialog is patched
 * (create-only keys such as `auto_sensors` are dropped there). State resets when the dialog opens.
 */
export function useNodeSave<N extends { id: number }, B>(opts: {
  open: boolean;
  existing: { id: number } | undefined;
  create: (body: B) => Promise<N>;
  update: (id: number, body: B) => Promise<N>;
  saveCreds: (id: number) => Promise<void>;
  forUpdate?: (body: B) => B;
  /** called once the node itself is saved and the credential failed (refresh lists) */
  onNodeSaved?: (node: N) => void;
}): (body: B) => Promise<N> {
  const done = useRef<Done<N> | null>(null);
  // [infra-S7] NL-V 5: a PATCH that moved the node answers `warnings` (one notice, never blocking)
  const moveWarnings = useMoveWarnings();
  useEffect(() => {
    if (opts.open) done.current = null;
  }, [opts.open]);

  return async (body: B) => {
    const key = JSON.stringify(body);
    const prev = done.current;
    let node: N;
    if (prev && prev.body === key) {
      node = prev.node; // unchanged since the node saved: only the credential is re-sent
    } else if (prev) {
      node = await opts.update(prev.node.id, (opts.forUpdate ?? ((b: B) => b))(body));
      moveWarnings(node);
    } else if (opts.existing) {
      node = await opts.update(opts.existing.id, body);
      moveWarnings(node);
    } else {
      node = await opts.create(body);
    }
    done.current = { node, body: key };
    try {
      await opts.saveCreds(node.id);
    } catch (e) {
      opts.onNodeSaved?.(node);
      throw new NodeSavedCredsError(node, e);
    }
    done.current = null;
    return node;
  };
}

/** A `PATCH` of a device created by this dialog: `auto_sensors` is a create-only key. */
export function withoutCreateOnly<B extends { auto_sensors?: unknown }>(body: B): B {
  const rest = { ...body };
  delete rest.auto_sensors;
  return rest;
}
