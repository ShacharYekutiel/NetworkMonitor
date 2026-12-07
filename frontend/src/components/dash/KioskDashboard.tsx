// [dash-D1] D1-F11: a kiosk screen with rotation rows shows the dashboard of the current step
// (api.md § [dash-D1] Kiosk screens): client-side rotation — the next step is fetched about 5 s
// before the current dwell ends and shown when the dwell ends (or as soon as it arrives after);
// a refresh of the screen (polling / `kiosk.refresh`) refetches the current step, so the rotation
// keeps its place. Widgets render without controls; `text` as plain text. Owner decision
// 2026-12-03: a dashboard taller than the screen is scaled to fit or scrolled slowly
// (`KioskFitFrame`, lib/kioskFit.ts); the dwell of a scrolled step is at least one pass.
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { MemoryRouter } from 'react-router';
import { kioskViewStep, type KioskDisplay, type KioskViewD1 } from '../../api/dashboards';
import { useMinWidth } from '../../hooks/media';
import { displayOf, fitScale, scrollPlan, viewportParam } from '../../lib/kioskFit';
import { cx } from '../ui';
import { DashGrid } from './DashGrid';
import type { WidgetCtx } from './WidgetFrame';

/** Seconds before the end of a dwell at which the next step is fetched. */
export const PREFETCH_S = 5;

export type RotatingView = KioskViewD1 & Record<string, unknown>;

/**
 * The view to show: `base` (step 0, kept fresh by the kiosk page) and then the steps of the
 * rotation, each after its `dwell_s`.
 */
export function useKioskRotation<V extends RotatingView>(
  token: string,
  base: V,
): { view: V; setMinDwell: (s: number) => void } {
  const [cur, setCur] = useState<V>(base);
  const curRef = useRef(cur);
  curRef.current = cur;
  const next = useRef<V | null>(null);
  const due = useRef(false);
  // [dash-D1] 2026-12-03: slow scroll needs one full pass — the dwell of a step is at least that
  const [minDwell, setMinDwellState] = useState(0);

  // a fresh base: refetch the step being shown (no rotation any more: the base itself)
  useEffect(() => {
    const step = curRef.current.rotation?.step ?? 0;
    if (!base.rotation || step === 0 || step >= base.rotation.count) {
      setCur(base);
      return;
    }
    const ac = new AbortController();
    kioskViewStep<V>(token, step, ac.signal, currentViewport())
      .then(setCur)
      .catch(() => undefined);
    return () => ac.abort();
  }, [base, token]);

  // the rotation: prefetch the next step, switch at the end of the dwell
  const rot = cur.rotation;
  // a refreshed view of the same step must not restart its dwell
  const rotKey = rot ? `${rot.step}/${rot.next_step}/${rot.dwell_s}/${rot.count}` : '';
  // when the step began (a longer minimum dwell re-plans the timers from here, never restarts)
  const started = useRef({ key: '', at: 0 });
  if (started.current.key !== rotKey) started.current = { key: rotKey, at: Date.now() };
  const setMinDwell = useCallback(
    (sec: number) => setMinDwellState((p) => (p === sec ? p : sec)),
    [],
  );
  useEffect(() => {
    if (!rot || rot.count < 2) return;
    next.current = null;
    due.current = false;
    const ac = new AbortController();
    const dwell = Math.max(rot.dwell_s, minDwell);
    const left = (s: number) => Math.max(0, started.current.at + s * 1000 - Date.now());
    const prefetch = window.setTimeout(
      () => {
        kioskViewStep<V>(token, rot.next_step, ac.signal, currentViewport())
          .then((v) => {
            next.current = v;
            if (due.current) setCur(v);
          })
          .catch(() => undefined);
      },
      left(Math.max(0, dwell - PREFETCH_S)),
    );
    const swap = window.setTimeout(() => {
      if (next.current) setCur(next.current);
      else due.current = true;
    }, left(dwell));
    return () => {
      ac.abort();
      window.clearTimeout(prefetch);
      window.clearTimeout(swap);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed by the step, not the object
  }, [rotKey, token, minDwell]);

  return { view: cur, setMinDwell };
}

/** The window's size as the `viewport` the kiosk reports ("1920x1080"). */
function currentViewport(): string | undefined {
  if (typeof window === 'undefined' || !window.innerWidth || !window.innerHeight) return undefined;
  return viewportParam(window.innerWidth, window.innerHeight);
}

/**
 * [dash-D1] 2026-12-03: reports the screen's size once it is shown and after a resize (the
 * editor warns when a dashboard is taller than this screen). Fire and forget.
 */
function useReportViewport(token: string, step: number) {
  const stepRef = useRef(step);
  stepRef.current = step;
  useEffect(() => {
    const ac = new AbortController();
    let timer = 0;
    const report = () => {
      void kioskViewStep(token, stepRef.current, ac.signal, currentViewport()).catch(
        () => undefined,
      );
    };
    report();
    const onResize = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(report, 2000);
    };
    window.addEventListener('resize', onResize);
    return () => {
      ac.abort();
      window.clearTimeout(timer);
      window.removeEventListener('resize', onResize);
    };
  }, [token]);
}

/** prefers-reduced-motion: reduce (false where matchMedia is unavailable). */
function useReducedMotion(): boolean {
  const q = '(prefers-reduced-motion: reduce)';
  const [on, setOn] = useState(
    () => typeof window !== 'undefined' && !!window.matchMedia?.(q).matches,
  );
  useEffect(() => {
    if (!window.matchMedia) return;
    const m = window.matchMedia(q);
    const h = () => setOn(m.matches);
    m.addEventListener?.('change', h);
    return () => m.removeEventListener?.('change', h);
  }, []);
  return on;
}

/**
 * The dashboard grid on a wall that nobody scrolls (owner decision 2026-12-03): taller than the
 * space left on the screen, it is scaled to fit ("fit": never clipped) or scrolled slowly down
 * and back ("scroll"; with reduced motion it pages instead). Reports the seconds of one scroll
 * pass so the rotation stays on this dashboard at least that long.
 */
export function KioskFitFrame({
  display,
  onMinDwell,
  children,
}: {
  display: KioskDisplay;
  onMinDwell?: (s: number) => void;
  children: ReactNode;
}) {
  const outer = useRef<HTMLDivElement>(null);
  const inner = useRef<HTMLDivElement>(null);
  const reduced = useReducedMotion();
  const [box, setBox] = useState({ height: 0, available: 0 });
  const [offset, setOffset] = useState(0);
  const [rtl, setRtl] = useState(false);

  // measure: the content's own height (transforms do not change it) and the space below the
  // frame's top down to the kiosk page's bottom padding
  useLayoutEffect(() => {
    const o = outer.current;
    const i = inner.current;
    if (!o || !i) return;
    const page = o.closest('[data-testid="kiosk"]');
    const measure = () => {
      const pad = page ? parseFloat(getComputedStyle(page).paddingBottom) || 0 : 0;
      const top = o.getBoundingClientRect().top + window.scrollY;
      const available = Math.max(1, Math.floor(window.innerHeight - top - pad));
      const height = i.offsetHeight;
      setRtl(getComputedStyle(o).direction === 'rtl');
      setBox((p) =>
        Math.abs(p.height - height) < 1 && Math.abs(p.available - available) < 1
          ? p
          : { height, available },
      );
    };
    measure();
    window.addEventListener('resize', measure);
    // The frame's top moves without a resize and without the content changing: the header wraps
    // when the clock and the "updated" time no longer fit next to the screen's name, the stale
    // banner comes and goes. So the space above is watched too: the size of everything before the
    // frame (its preceding siblings and those of its ancestors, up to the kiosk page), and the
    // elements added or removed there. Without it the frame kept its old height and the page
    // itself grew (and scrolled) by the header's extra row.
    const ancestors: Element[] = [];
    for (let a = o.parentElement; a && a !== document.body; a = a.parentElement) {
      ancestors.push(a);
      if (a === page) break;
    }
    let ro: ResizeObserver | null = null;
    const watch = () => {
      if (!ro) return;
      ro.disconnect();
      ro.observe(i);
      for (const el of [o, ...ancestors])
        for (let s = el.previousElementSibling; s; s = s.previousElementSibling) ro.observe(s);
    };
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(measure);
      watch();
    }
    let mo: MutationObserver | null = null;
    if (typeof MutationObserver !== 'undefined') {
      mo = new MutationObserver(() => {
        watch();
        measure();
      });
      for (const a of ancestors) mo.observe(a, { childList: true });
    }
    return () => {
      window.removeEventListener('resize', measure);
      ro?.disconnect();
      mo?.disconnect();
    };
  }, []);

  const tall = box.height > box.available && box.available > 0;
  const scale = display === 'fit' ? fitScale(box.height, box.available) : 1;
  const plan = useMemo(
    () => scrollPlan(display === 'scroll' && tall ? box.height : 0, box.available, reduced),
    [display, tall, box.height, box.available, reduced],
  );

  useEffect(() => {
    onMinDwell?.(plan.pass_s);
  }, [plan.pass_s, onMinDwell]);

  // the scroll timeline (from when this dashboard appeared; a data refresh keeps its place)
  const t0 = useRef(Date.now());
  useEffect(() => {
    if (plan.max === 0) {
      setOffset(0);
      return;
    }
    let raf = 0;
    let tick = 0;
    const frame = () => setOffset(Math.round(plan.at((Date.now() - t0.current) / 1000)));
    if (reduced) {
      frame();
      tick = window.setInterval(frame, 1000); // pages: no animation, a jump per page
    } else {
      const loop = () => {
        frame();
        raf = window.requestAnimationFrame(loop);
      };
      raf = window.requestAnimationFrame(loop);
    }
    return () => {
      window.cancelAnimationFrame(raf);
      window.clearInterval(tick);
    };
  }, [plan, reduced]);

  const scaled = scale < 1;
  const scrolling = display === 'scroll' && tall;
  return (
    <div
      ref={outer}
      data-testid="kiosk-fit"
      data-display={display}
      data-tall={tall || undefined}
      data-scale={scaled ? scale.toFixed(3) : undefined}
      data-offset={scrolling ? offset : undefined}
      className={cx((scaled || scrolling) && 'overflow-hidden')}
      style={
        scaled
          ? { height: Math.ceil(box.height * scale) }
          : scrolling
            ? { height: box.available }
            : undefined
      }
    >
      <div
        ref={inner}
        style={
          scaled
            ? {
                width: `${100 / scale}%`,
                transform: `scale(${scale})`,
                transformOrigin: rtl ? 'top right' : 'top left',
              }
            : scrolling
              ? { transform: `translateY(${-offset}px)` }
              : undefined
        }
      >
        {children}
      </div>
    </div>
  );
}

/** The dashboard of one step, rendered for a wall screen. */
export function KioskDashboard({
  dashboard,
  display = 'fit',
  onMinDwell,
}: {
  dashboard: NonNullable<KioskViewD1['dashboard']>;
  display?: KioskDisplay;
  onMinDwell?: (s: number) => void;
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
        <KioskFitFrame display={display} onMinDwell={onMinDwell}>
          <DashGrid
            key={`${dashboard.id}:${dashboard.revision}`}
            definition={dashboard.definition}
            data={dashboard.data}
            ctx={ctx}
            phone={phone}
          />
        </KioskFitFrame>
      </section>
    </MemoryRouter>
  );
}

/** The kiosk page's body while the screen has rotation rows. */
export function KioskRotation<V extends RotatingView>({ token, view }: { token: string; view: V }) {
  const { view: cur, setMinDwell } = useKioskRotation(token, view);
  const step = cur.rotation?.step ?? 0;
  useReportViewport(token, step);
  if (!cur.dashboard) return null;
  return (
    <KioskDashboard
      // a new step starts its own scroll from the top
      key={`${step}:${cur.dashboard.id}`}
      dashboard={cur.dashboard}
      display={displayOf(cur.rotation?.display)}
      onMinDwell={setMinDwell}
    />
  );
}
