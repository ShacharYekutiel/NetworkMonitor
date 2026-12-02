// [dash-D1] D1-F11: a kiosk screen with rotation rows shows the dashboard of the current step
// (api.md § [dash-D1] Kiosk screens): client-side rotation — the next step is fetched about 5 s
// before the current dwell ends and shown when the dwell ends (or as soon as it arrives after);
// a refresh of the screen (polling / `kiosk.refresh`) refetches the current step, so the rotation
// keeps its place. Widgets render without controls; `text` as plain text.
import { useEffect, useRef, useState } from 'react';
import { MemoryRouter } from 'react-router';
import { kioskViewStep, type KioskViewD1 } from '../../api/dashboards';
import { useMinWidth } from '../../hooks/media';
import { DashGrid } from './DashGrid';
import type { WidgetCtx } from './WidgetFrame';

/** Seconds before the end of a dwell at which the next step is fetched. */
export const PREFETCH_S = 5;

export type RotatingView = KioskViewD1 & Record<string, unknown>;

/**
 * The view to show: `base` (step 0, kept fresh by the kiosk page) and then the steps of the
 * rotation, each after its `dwell_s`.
 */
export function useKioskRotation<V extends RotatingView>(token: string, base: V): V {
  const [cur, setCur] = useState<V>(base);
  const curRef = useRef(cur);
  curRef.current = cur;
  const next = useRef<V | null>(null);
  const due = useRef(false);

  // a fresh base: refetch the step being shown (no rotation any more: the base itself)
  useEffect(() => {
    const step = curRef.current.rotation?.step ?? 0;
    if (!base.rotation || step === 0 || step >= base.rotation.count) {
      setCur(base);
      return;
    }
    const ac = new AbortController();
    kioskViewStep<V>(token, step, ac.signal)
      .then(setCur)
      .catch(() => undefined);
    return () => ac.abort();
  }, [base, token]);

  // the rotation: prefetch the next step, switch at the end of the dwell
  const rot = cur.rotation;
  // a refreshed view of the same step must not restart its dwell
  const rotKey = rot ? `${rot.step}/${rot.next_step}/${rot.dwell_s}/${rot.count}` : '';
  useEffect(() => {
    if (!rot || rot.count < 2) return;
    next.current = null;
    due.current = false;
    const ac = new AbortController();
    const prefetch = window.setTimeout(
      () => {
        kioskViewStep<V>(token, rot.next_step, ac.signal)
          .then((v) => {
            next.current = v;
            if (due.current) setCur(v);
          })
          .catch(() => undefined);
      },
      Math.max(0, rot.dwell_s - PREFETCH_S) * 1000,
    );
    const swap = window.setTimeout(() => {
      if (next.current) setCur(next.current);
      else due.current = true;
    }, rot.dwell_s * 1000);
    return () => {
      ac.abort();
      window.clearTimeout(prefetch);
      window.clearTimeout(swap);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed by the step, not the object
  }, [rotKey, token]);

  return cur;
}

/** The dashboard of one step, rendered for a wall screen. */
export function KioskDashboard({
  dashboard,
}: {
  dashboard: NonNullable<KioskViewD1['dashboard']>;
}) {
  const phone = !useMinWidth(640);
  const ctx: WidgetCtx = {
    canEdit: false,
    variables: dashboard.definition.variables,
    kiosk: true,
    phone,
  };
  return (
    // links of the shared widgets need a router; the wall screen has none (they go nowhere)
    <MemoryRouter>
      <section
        data-testid="kiosk-dashboard"
        data-dashboard-id={dashboard.id}
        aria-label={dashboard.name}
      >
        <h2 dir="auto" className="m-0 mb-4 text-[26px] font-semibold text-ink-muted">
          {dashboard.name}
        </h2>
        <DashGrid
          key={`${dashboard.id}:${dashboard.revision}`}
          definition={dashboard.definition}
          data={dashboard.data}
          ctx={ctx}
          phone={phone}
        />
      </section>
    </MemoryRouter>
  );
}

/** The kiosk page's body while the screen has rotation rows. */
export function KioskRotation<V extends RotatingView>({ token, view }: { token: string; view: V }) {
  const cur = useKioskRotation(token, view);
  if (!cur.dashboard) return null;
  return <KioskDashboard dashboard={cur.dashboard} />;
}
