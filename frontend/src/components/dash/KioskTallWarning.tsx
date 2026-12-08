// [dash-D1] Owner decision 2026-12-03: the editor always says when the dashboard is taller than
// one screen of a wall screen that shows it (nobody scrolls a wall), at that screen's size (the
// size it reported, else 1920×1080 assumed), and what the screen does about it: scale it to fit,
// scroll it slowly — or, when fitting would make the text too small, that it is too tall to fit
// legibly (slow scroll or splitting it across the rotation). Not dismissible: it goes away when
// the dashboard fits.
//
// Compact (QA open item 5): with two or more such screens, one summary line with the count comes
// first and the per-screen warnings open on demand (a disclosure button, aria-expanded). Collapsed
// by default at phone width (< 640 px), open by default on wider screens; what the user chose
// stays while the editor is open. One screen: its warning as it is, no summary.
import { useId, useState } from 'react';
import type { DashboardDefinition, KioskScreenRef } from '../../api/dashboards';
import { useMinWidth } from '../../hooks/media';
import { useInfraT } from '../../i18n/infra';
import { ASSUMED_VIEWPORT, displayOf, FIT_FLOOR, kioskFit } from '../../lib/kioskFit';
import { ChevronIcon } from '../icons';
import { Banner } from '../kit';
import { cx } from '../ui';

/** The dashboards' phone breakpoint (pages/dash/DashboardView.tsx PHONE_MAX). */
const PHONE_MAX = 640;

export function KioskTallWarnings({
  definition,
  screens,
}: {
  definition: DashboardDefinition;
  screens: readonly KioskScreenRef[];
}) {
  const ti = useInfraT();
  const phone = !useMinWidth(PHONE_MAX);
  const [chosen, setChosen] = useState<boolean | null>(null);
  const listId = useId();
  const items = screens
    .map((s) => {
      const vp = s.viewport ?? ASSUMED_VIEWPORT;
      // a long name wraps the wall's header: the estimate reserves that row
      const fit = kioskFit(definition, vp, false, s.name);
      const display = displayOf(s.display);
      const kind = display === 'scroll' ? 'scroll' : fit.illegible ? 'illegible' : 'fit';
      return { s, vp, fit, kind };
    })
    .filter((x) => x.fit.tall);
  if (!items.length) return null;

  const warnings = items.map(({ s, vp, fit, kind }) => {
    const vars = {
      screen: s.name,
      size: `${vp.w}×${vp.h}`,
      assumed: s.viewport ? '' : ti('dash.kiosk.tall.assumed'),
      pct: Math.floor(fit.scale * 100),
      floor: Math.round(FIT_FLOOR * 100),
      s: fit.pass_s,
    };
    return (
      <div key={s.id} data-testid="kiosk-tall" data-screen-id={s.id} data-kind={kind}>
        <Banner tone="warn" title={ti(`dash.kiosk.tall.${kind}Title`, vars)}>
          <span dir="auto">{ti(`dash.kiosk.tall.${kind}`, vars)}</span>
        </Banner>
      </div>
    );
  });

  if (items.length === 1) {
    return (
      <div className="mb-4 grid gap-2" data-testid="dash-kiosk-tall">
        {warnings}
      </div>
    );
  }

  const open = chosen ?? !phone;
  const illegible = items.filter((x) => x.kind === 'illegible').length;
  return (
    <div className="mb-4 grid gap-2" data-testid="dash-kiosk-tall" data-open={open}>
      <div data-testid="kiosk-tall-summary">
        <Banner
          tone="warn"
          title={ti('dash.kiosk.tall.summaryTitle', { count: items.length })}
          actions={
            <button
              type="button"
              data-testid="dash-kiosk-tall-toggle"
              aria-expanded={open}
              aria-controls={listId}
              onClick={() => setChosen(!open)}
              className="inline-flex min-h-9 items-center gap-1 rounded-full px-2.5 text-[13px] font-medium text-accent-ink hover:bg-chip focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus"
            >
              <ChevronIcon
                size={14}
                aria-hidden="true"
                className={cx('transition-transform', open ? 'rotate-90' : 'rtl:rotate-180')}
              />
              {ti('dash.kiosk.tall.details')}
            </button>
          }
        >
          {illegible > 0 && (
            <span dir="auto">{ti('dash.kiosk.tall.summaryIllegible', { count: illegible })}</span>
          )}
        </Banner>
      </div>
      <div
        id={listId}
        data-testid="dash-kiosk-tall-list"
        hidden={!open}
        className={open ? 'grid gap-2' : 'hidden'}
      >
        {warnings}
      </div>
    </div>
  );
}
