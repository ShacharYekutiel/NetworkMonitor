// [infra-F0] F0-F1: the header and health strips of a server's device page (architecture
// § IT.3.11): the infrastructure kind, the detected product / version of each binding with its
// version badge, the collection status per source (with "retry" for admins), and one health item
// per binding (the worst status of its queries).
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  infraApi,
  qkInfra,
  type Binding,
  type InfraKind,
  type QueryStatus,
} from '../../../api/infra';
import type { Status } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { STATUS_DOT, statusClass } from '../../../lib/status';
import { l10n } from '../../dash/widgetUtil';
import { Chip, cx } from '../../ui';
import { CollectionStatus } from '../credentials/CollectionStatus';
import { VersionBadge } from '../bindings/VersionBadge';
import { SupportText } from '../bindings/SupportText';

const QUERY_STATUS: Record<QueryStatus, Status> = {
  ok: 'up',
  denied: 'down',
  error: 'down',
  timeout: 'down',
  not_present: 'warning',
  unsupported_version: 'warning',
};
const RANK: Record<Status, number> = {
  down: 5,
  unreachable: 4,
  warning: 3,
  unknown: 2,
  paused: 1,
  up: 0,
};

/** The health of a binding: the worst status of its queries (paused / never collected apart). */
export function bindingHealth(b: Binding): {
  status: Status;
  reason: QueryStatus | 'paused' | 'none';
} {
  if (b.state === 'paused') return { status: 'paused', reason: 'paused' };
  let worst: { status: Status; reason: QueryStatus | 'none' } = {
    status: 'unknown',
    reason: 'none',
  };
  for (const q of b.queries) {
    if (!q.last_status) continue;
    const s = QUERY_STATUS[q.last_status];
    if (worst.reason === 'none' || RANK[s] > RANK[worst.status])
      worst = { status: s, reason: q.last_status };
  }
  return worst;
}

/**
 * A detected fact as text: a string as it is; a boolean as he / en "yes" / "no" (never "true");
 * absent → null (not determined yet).
 */
export function factText(
  facts: Record<string, string | boolean> | null | undefined,
  key: string,
  yesNo?: (v: boolean) => string,
): string | null {
  const v = facts?.[key];
  if (v === undefined || v === null) return null;
  if (typeof v === 'boolean') return yesNo ? yesNo(v) : null;
  return v;
}

/** A boolean fact: true / false as stored; absent (or not a boolean) → null (not determined yet). */
export function factBool(
  facts: Record<string, string | boolean> | null | undefined,
  key: string,
): boolean | null {
  const v = facts?.[key];
  return typeof v === 'boolean' ? v : null;
}

/** How often the bindings are re-read while one has `first_run` set. */
export const FIRST_RUN_POLL_MS = 5000;

export function useBindings(deviceId: number, enabled = true) {
  return useQuery({
    queryKey: qkInfra.bindings(deviceId),
    queryFn: () => infraApi.bindings(deviceId),
    enabled,
    // [infra-S6] f6edc6b: while a binding waits for (or runs) its first run, follow it until done
    refetchInterval: (q) =>
      q.state.data?.items.some((b) => b.first_run) ? FIRST_RUN_POLL_MS : false,
  });
}

export function ServerStrips({ deviceId, kind }: { deviceId: number; kind: InfraKind }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const bindings = useBindings(deviceId);
  const items = bindings.data?.items ?? [];
  return (
    <div className="grid gap-3" data-testid="server-strips">
      <div className="flex flex-wrap items-center gap-2" data-testid="server-header">
        <Chip tone="accent">{ti(`f0.kind.${kind}`)}</Chip>
        {items.map((b) => {
          const product =
            factText(b.detected_facts, 'product') ?? l10n(b.template_name, i18n.language);
          const cluster = b.detected_facts?.cluster_member;
          return (
            <span key={b.id} className="inline-flex flex-wrap items-center gap-1.5 text-sm">
              <bdi dir="ltr" className="font-medium">
                {b.detected_version
                  ? ti('f0.detected', { product, version: b.detected_version })
                  : product}
              </bdi>
              <VersionBadge status={b.version_status} phase={b.support?.phase} />
              {/* [infra-S1] S1 decision 6: the vendor-support phase and its end */}
              <SupportText support={b.support} />
              {/* [infra-S4] a boolean fact as a word (true → "cluster member"; absent = not known yet) */}
              {cluster === true && (
                <span data-testid="fact-cluster-member">
                  <Chip>{ti('s4.member.fact')}</Chip>
                </span>
              )}
            </span>
          );
        })}
        <CollectionStatus deviceId={deviceId} />
      </div>
      {items.length > 0 && (
        <ul
          className="m-0 flex list-none flex-wrap gap-2 p-0"
          aria-label={ti('f0.health.title')}
          data-testid="server-health"
        >
          {items.map((b) => {
            const h = bindingHealth(b);
            return (
              <li
                key={b.id}
                className="inline-flex items-center gap-2 rounded-full bg-chip px-3 py-1 text-[13px]"
                data-status={h.status}
              >
                <span
                  aria-hidden="true"
                  className={cx('h-2.5 w-2.5 rounded-full', statusClass(h.status, STATUS_DOT))}
                />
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
