// [infra-S5] A cap that bites is visible (visible-degradation rule): per binding row of the bindings
// tab, one request — GET /api/bindings/{id}/sets — made only while the row is on screen; for each set
// whose `last_sync_result.capped` is above 0, "Showing N of M — capped by <setting>" with a link to
// that setting's row (`limit_setting`, item 20), or the set's own limit when no setting is named.
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { infraApi, qkInfra, type InstanceSet } from '../../../api/infra';
import { useAuth } from '../../../hooks/auth';
import { l10n } from '../../../lib/templates';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber, formatRelative } from '../../../lib/format';
import { StatusGlyph } from '../../Status';
import { limitAnchor } from '../settings/InfraLimits';

/** True once the element has been on screen (no IntersectionObserver, e.g. tests: at once). */
export function useSeen<T extends Element>(): [React.RefObject<T | null>, boolean] {
  const ref = useRef<T | null>(null);
  const [seen, setSeen] = useState(typeof IntersectionObserver === 'undefined');
  useEffect(() => {
    if (seen || !ref.current) return;
    const io = new IntersectionObserver((es) => {
      if (es.some((e) => e.isIntersecting)) setSeen(true);
    });
    io.observe(ref.current);
    return () => io.disconnect();
  }, [seen]);
  return [ref, seen];
}

/** [ש5] The sync line of a set: its "new" / "missing" marks and when the next sync runs. Shown
 * for a set that has synced, or that has a mark. */
export const syncedSets = (items: InstanceSet[]) =>
  items.filter((s) => s.last_sync_at || (s.counts.new ?? 0) > 0 || s.counts.missing > 0);

/** The capped sets of a sync answer: capped > 0. */
export const cappedSets = (items: InstanceSet[]) =>
  items.filter((s) => (Number(s.last_sync_result?.capped) || 0) > 0);

export function SetCapNotes({ bindingId, enabled }: { bindingId: number; enabled: boolean }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const [ref, seen] = useSeen<HTMLDivElement>();
  const q = useQuery({
    queryKey: qkInfra.bindingSets(bindingId),
    queryFn: () => infraApi.bindingSets(bindingId),
    enabled: enabled && seen,
    staleTime: 30_000,
  });
  const capped = cappedSets(q.data?.items ?? []);
  return (
    <div ref={ref} data-testid="set-cap-notes">
      {capped.map((s) => {
        const shown = s.counts.monitored;
        const total = shown + (Number(s.last_sync_result?.capped) || 0);
        const key = s.last_sync_result?.limit_setting;
        const name = key ? ti(`limits.name.${key}`, { defaultValue: key }) : '';
        return (
          <p
            key={s.id}
            className="m-0 flex min-w-0 items-start gap-1.5 text-[13px] text-status-warning"
            data-testid="set-capped"
            data-set={s.set_key}
          >
            <span className="mt-0.5 shrink-0">
              <StatusGlyph status="warning" size={14} />
            </span>
            <span className="min-w-0">
              <b dir="auto">{l10n(s.name, i18n.language) || s.set_key}</b>
              {': '}
              {ti('s5.cap.showing', { n: formatNumber(shown, 0), total: formatNumber(total, 0) })}
              {' — '}
              {key ? (
                <>
                  {ti('s5.cap.bySetting')}{' '}
                  {isAdmin ? (
                    <Link
                      to={`/settings?tab=features#${limitAnchor(key)}`}
                      className="text-accent-ink underline underline-offset-2"
                    >
                      {name}
                    </Link>
                  ) : (
                    <span className="font-medium">{name}</span>
                  )}
                </>
              ) : (
                ti('s5.cap.byList', { max: formatNumber(s.max_instances, 0) })
              )}
            </span>
          </p>
        );
      })}
      {syncedSets(q.data?.items ?? []).map((s) => {
        const n = s.counts.new ?? 0;
        const next = s.next_sync_at ?? null;
        const due = !next || new Date(next).getTime() <= Date.now();
        return (
          <p
            key={`sync-${s.id}`}
            className="m-0 flex min-w-0 flex-wrap items-center gap-x-2 text-[13px] text-ink-muted"
            data-testid="set-sync"
            data-set={s.set_key}
          >
            <b dir="auto" className="font-medium text-ink">
              {l10n(s.name, i18n.language) || s.set_key}
            </b>
            {n > 0 && (
              <span className="rounded bg-accent-soft px-1.5 text-accent-ink" data-testid="set-new">
                {ti('s5.sync.new', { n: formatNumber(n, 0) })}
              </span>
            )}
            {s.counts.missing > 0 && (
              <span className="text-status-warning" data-testid="set-missing">
                {ti('s5.sync.missing', { n: formatNumber(s.counts.missing, 0) })}
              </span>
            )}
            <span data-testid="set-next" title={next ? formatDateTime(next) : undefined}>
              {due ? ti('s5.sync.nextSoon') : ti('s5.sync.next', { when: formatRelative(next) })}
            </span>
          </p>
        );
      })}
    </div>
  );
}
