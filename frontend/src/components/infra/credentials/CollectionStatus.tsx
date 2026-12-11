// [infra-F0] F0-F3: collection status per source on the device page (api.md § [infra-F0]
// `GET /api/devices/{id}/infra/collection` → CollectionState, live `infra.collection` frames):
// state with glyph and word, last success, the sanitised error, the credential's name, the back-off
// ("paused until …" — never silent) and "Retry now" for admins.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { infraApi, qkInfra, type CollectionState } from '../../../api/infra';
import type { Status, WsMessage } from '../../../api/types';
import { useAuth } from '../../../hooks/auth';
import { useLiveMessages } from '../../../hooks/live';
import { serverText, useInfraT } from '../../../i18n/infra';
import { STATUS_TEXT, statusClass } from '../../../lib/status';
import { StatusGlyph } from '../../Status';
import { useToast } from '../../toast';
import { Button, cx } from '../../ui';
import { NetCause } from '../../NetCause';

export const COLLECTION_STATUS: Record<CollectionState['state'], Status> = {
  ok: 'up',
  failed: 'down',
  backoff: 'paused',
  disabled: 'paused',
};

// a WebSocket type, not a string key (template literal: the i18n key scan skips it)
const INFRA_COLLECTION = `infra.collection` as WsMessage['type'];

/** Replaces the (device, source) row of a live frame in the cached list. */
export function applyCollectionFrame(
  items: CollectionState[] | undefined,
  frame: CollectionState,
): CollectionState[] {
  const list = items ?? [];
  const i = list.findIndex((x) => x.source === frame.source);
  return i < 0 ? [...list, frame] : list.map((x, j) => (j === i ? frame : x));
}

export function CollectionStatus({ deviceId }: { deviceId: number }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const coll = useQuery({
    queryKey: qkInfra.collection(deviceId),
    queryFn: () => infraApi.collection(deviceId),
  });
  useLiveMessages([INFRA_COLLECTION], (m) => {
    const f = (m as unknown as { data: CollectionState }).data;
    if (!f || f.device_id !== deviceId) return;
    qc.setQueryData(
      qkInfra.collection(deviceId),
      (old: { items: CollectionState[] } | undefined) => ({
        items: applyCollectionFrame(old?.items, f),
      }),
    );
  });
  const retry = useMutation({
    mutationFn: (source: string) => infraApi.retryCollection(deviceId, source),
    onSuccess: () => {
      toast.push('success', ti('f0.coll.retried'));
      void qc.invalidateQueries({ queryKey: qkInfra.collection(deviceId) });
    },
  });
  const fmt = (iso: string) =>
    new Date(iso).toLocaleString(i18n.language === 'he' ? 'he-IL' : 'en-GB', {
      dateStyle: 'short',
      timeStyle: 'short',
    });
  return (
    <>
      {(coll.data?.items ?? []).map((c) => {
        const st = COLLECTION_STATUS[c.state] ?? 'unknown';
        return (
          <span
            key={c.source}
            className="inline-flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-[13px] text-ink-muted"
            data-testid="collection"
            data-state={c.state}
          >
            <span
              className={cx(
                'inline-flex items-center gap-1 font-medium',
                statusClass(st, STATUS_TEXT),
              )}
            >
              <StatusGlyph status={st} />
              <bdi dir="ltr">{c.source}</bdi>: {ti(`f0.coll.${c.state}`)}
            </span>
            <span>
              ·{' '}
              {c.last_success_at
                ? ti('f0.coll.last', { time: fmt(c.last_success_at) })
                : ti('f0.coll.never')}
            </span>
            {c.state === 'backoff' && c.backoff_until && (
              <span className="text-ink" data-testid="collection-backoff">
                · {ti('f0.coll.pausedUntil', { time: fmt(c.backoff_until) })}
              </span>
            )}
            {c.error && (
              <bdi dir="auto" className="text-status-down">
                ·{' '}
                {c.error_step
                  ? `${ti(`f0.test.step.${c.error_step}`, { defaultValue: c.error_step })}: `
                  : ''}
                {serverText(c.error, c.error_l10n, i18n.language)}
              </bdi>
            )}
            {/* [1.10.0] owner item 3: the plain cause + what to check */}
            <NetCause cause={c.cause} hints={c.hints} className="basis-full" />
            {c.credential && (
              <span>
                · {ti('f0.coll.credential')}{' '}
                <bdi dir="auto">{serverText(c.credential, c.credential_l10n, i18n.language)}</bdi>
              </span>
            )}
            {isAdmin && c.state !== 'ok' && c.state !== 'disabled' && (
              <Button
                size="sm"
                variant="ghost"
                busy={retry.isPending && retry.variables === c.source}
                onClick={() => retry.mutate(c.source)}
                data-testid="collection-retry"
              >
                {ti('f0.coll.retry')}
              </Button>
            )}
          </span>
        );
      })}
    </>
  );
}
