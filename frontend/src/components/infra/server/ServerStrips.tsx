// [infra-F0] F0-F1: the header and health strips of a server's device page (architecture
// § IT.3.11): the infrastructure kind, the detected product / version of each binding with its
// version badge, the collection status per source (with "retry" for admins), and one health item
// per binding (the worst status of its queries).
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { infraApi, qkInfra, type Binding, type InfraKind, type QueryStatus } from '../../../api/infra';
import type { Status } from '../../../api/types';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { STATUS_DOT, statusClass } from '../../../lib/status';
import { l10n } from '../../dash/widgetUtil';
import { useToast } from '../../toast';
import { Button, Chip, cx } from '../../ui';
import { VersionBadge } from '../bindings/VersionBadge';

const QUERY_STATUS: Record<QueryStatus, Status> = {
  ok: 'up',
  denied: 'down',
  error: 'down',
  timeout: 'down',
  not_present: 'warning',
  unsupported_version: 'warning',
};
const RANK: Record<Status, number> = { down: 5, unreachable: 4, warning: 3, unknown: 2, paused: 1, up: 0 };

/** The health of a binding: the worst status of its queries (paused / never collected apart). */
export function bindingHealth(b: Binding): { status: Status; reason: QueryStatus | 'paused' | 'none' } {
  if (b.state === 'paused') return { status: 'paused', reason: 'paused' };
  let worst: { status: Status; reason: QueryStatus | 'none' } = { status: 'unknown', reason: 'none' };
  for (const q of b.queries) {
    if (!q.last_status) continue;
    const s = QUERY_STATUS[q.last_status];
    if (worst.reason === 'none' || RANK[s] > RANK[worst.status]) worst = { status: s, reason: q.last_status };
  }
  return worst;
}

export function useBindings(deviceId: number) {
  return useQuery({ queryKey: qkInfra.bindings(deviceId), queryFn: () => infraApi.bindings(deviceId) });
}

export function ServerStrips({ deviceId, kind }: { deviceId: number; kind: InfraKind }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const bindings = useBindings(deviceId);
  const coll = useQuery({ queryKey: qkInfra.collection(deviceId), queryFn: () => infraApi.collection(deviceId) });
  const retry = useMutation({
    mutationFn: (source: string) => infraApi.retryCollection(deviceId, source),
    onSuccess: () => {
      toast.push('success', ti('f0.coll.retried'));
      void qc.invalidateQueries({ queryKey: qkInfra.collection(deviceId) });
    },
  });
  const fmt = (iso: string) =>
    new Date(iso).toLocaleString(i18n.language === 'he' ? 'he-IL' : 'en-GB', { dateStyle: 'short', timeStyle: 'short' });
  const items = bindings.data?.items ?? [];
  return (
    <div className="grid gap-3" data-testid="server-strips">
      <div className="flex flex-wrap items-center gap-2" data-testid="server-header">
        <Chip tone="accent">{ti(`f0.kind.${kind}`)}</Chip>
        {items.map((b) => {
          const product = b.detected_facts?.product ?? l10n(b.template_name, i18n.language);
          return (
            <span key={b.id} className="inline-flex flex-wrap items-center gap-1.5 text-sm">
              <bdi dir="ltr" className="font-medium">
                {b.detected_version ? ti('f0.detected', { product, version: b.detected_version }) : product}
              </bdi>
              <VersionBadge status={b.version_status} />
            </span>
          );
        })}
        {(coll.data?.items ?? []).map((c) => (
          <span key={c.source} className="inline-flex items-center gap-1.5 text-[13px] text-ink-muted" data-testid="collection" data-state={c.state}>
            <span
              aria-hidden="true"
              className={cx('h-2 w-2 rounded-full', statusClass(c.state === 'ok' ? 'up' : c.state === 'disabled' ? 'paused' : 'down', STATUS_DOT))}
            />
            <bdi dir="ltr">{c.source}</bdi>: {ti(`f0.coll.${c.state}`)}
            {' · '}
            {c.last_success_at ? ti('f0.coll.last', { time: fmt(c.last_success_at) }) : ti('f0.coll.never')}
            {c.error && <bdi dir="auto" className="text-status-down"> · {c.error}</bdi>}
            {isAdmin && c.state !== 'ok' && c.state !== 'disabled' && (
              <Button size="sm" variant="ghost" busy={retry.isPending} onClick={() => retry.mutate(c.source)}>
                {ti('f0.coll.retry')}
              </Button>
            )}
          </span>
        ))}
      </div>
      {items.length > 0 && (
        <ul className="m-0 flex list-none flex-wrap gap-2 p-0" aria-label={ti('f0.health.title')} data-testid="server-health">
          {items.map((b) => {
            const h = bindingHealth(b);
            return (
              <li key={b.id} className="inline-flex items-center gap-2 rounded-full bg-chip px-3 py-1 text-[13px]" data-status={h.status}>
                <span aria-hidden="true" className={cx('h-2.5 w-2.5 rounded-full', statusClass(h.status, STATUS_DOT))} />
                <bdi>{l10n(b.template_name, i18n.language)}</bdi>
                <span className="text-ink-muted">{ti(`f0.health.${h.reason}`)}</span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
